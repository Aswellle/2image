"""
services/generation/provider_health.py — Health tracking & circuit breaker
────────────────────────────────────────────────────────────────────────
Tracks per-provider success rate, latency, consecutive failures,
and implements a simple circuit breaker (HEALTHY → DEGRADED → OPEN → HALF_OPEN).

状态为进程内单例，重启后清零：熔断只用于保护当前会话，避免把一次
临时故障长期带入下一次启动。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


class HealthState:
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class ProviderHealth:
    """Mutable health record for a single provider."""

    provider_id: str
    consecutive_failures: int = 0
    successes: int = 0
    failures: int = 0
    avg_latency_ms: float = 0.0
    last_error_code: str | None = None
    last_failure_at: float | None = None
    cooldown_until: float | None = None
    _state: str = HealthState.HEALTHY
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # Thresholds
    DEGRADE_THRESHOLD: int = field(default=3, init=False)
    OPEN_THRESHOLD: int = field(default=5, init=False)
    COOLDOWN_SECONDS: float = field(default=30.0, init=False)
    HALF_OPEN_MAX: int = field(default=1, init=False)
    _half_open_probes: int = field(default=0, init=False)

    def record_success(self, latency_ms: float = 0.0) -> None:
        with self._lock:
            self.successes += 1
            self.consecutive_failures = 0
            if latency_ms > 0:
                # Exponential moving average
                if self.avg_latency_ms == 0:
                    self.avg_latency_ms = latency_ms
                else:
                    self.avg_latency_ms = self.avg_latency_ms * 0.7 + latency_ms * 0.3
            # 成功即恢复健康：DEGRADED 若不在成功后复位，会一直背着
            # 罚分被路由降级，直到进程重启——健康状态机不能只降不升。
            if self._state != HealthState.HEALTHY:
                self._state = HealthState.HEALTHY
                self.cooldown_until = None
                self._half_open_probes = 0

    def record_failure(self, error_code: str | None = None) -> None:
        with self._lock:
            self.failures += 1
            self.consecutive_failures += 1
            self.last_error_code = error_code
            self.last_failure_at = time.monotonic()

            if self._state == HealthState.HALF_OPEN:
                # 探测失败：重新熔断并重置冷却，探针名额一并归还
                self._state = HealthState.OPEN
                self.cooldown_until = time.monotonic() + self.COOLDOWN_SECONDS
                self._half_open_probes = 0
            if self.consecutive_failures >= self.OPEN_THRESHOLD:
                self._state = HealthState.OPEN
                self.cooldown_until = time.monotonic() + self.COOLDOWN_SECONDS
            elif self.consecutive_failures >= self.DEGRADE_THRESHOLD:
                self._state = HealthState.DEGRADED

    @property
    def state(self) -> str:
        with self._lock:
            # Check if cooldown expired for OPEN state
            if self._state == HealthState.OPEN and self.cooldown_until:
                if time.monotonic() >= self.cooldown_until:
                    self._state = HealthState.HALF_OPEN
            return self._state

    @property
    def is_available(self) -> bool:
        """Can this provider be tried? HALF_OPEN 只放行单个探针。

        注意：本查询带副作用——HALF_OPEN 下放行即占用探针名额。占用的
        调用方必须以 record_success / record_failure 结算；没有产生成败
        结论就退出的路径（取消、截止时间到点）要调用 release_probe()。
        """
        state = self.state
        if state == HealthState.HALF_OPEN:
            with self._lock:
                if self._half_open_probes >= self.HALF_OPEN_MAX:
                    return False  # 已有并发探针，其余调用者继续等待
                self._half_open_probes += 1
                return True
        return state in (HealthState.HEALTHY, HealthState.DEGRADED)

    def release_probe(self) -> None:
        """归还 is_available 占用的 HALF_OPEN 探针名额。

        HALF_OPEN 没有超时出口：名额不归还，该接口在本次会话内就一直
        被跳过。状态已离开 HALF_OPEN（并发请求已结算）时为空操作。
        """
        with self._lock:
            if self._state == HealthState.HALF_OPEN and self._half_open_probes > 0:
                self._half_open_probes -= 1

    def would_be_available(self) -> bool:
        """纯查询：此刻能否发起调用，不占用探针名额。"""
        state = self.state
        if state == HealthState.HALF_OPEN:
            with self._lock:
                return self._half_open_probes < self.HALF_OPEN_MAX
        return state in (HealthState.HEALTHY, HealthState.DEGRADED)

    @property
    def success_rate(self) -> float:
        with self._lock:
            total = self.successes + self.failures
            if total == 0:
                return 1.0  # No data = assume healthy
            return self.successes / total

    def score(self) -> float:
        """
        Routing score: higher = better candidate.
        Used by the health-aware router.
        """
        state = self.state
        if state == HealthState.OPEN:
            return 0.0
        base = 100.0
        if state == HealthState.DEGRADED:
            base -= 40.0
        elif state == HealthState.HALF_OPEN:
            base -= 20.0
        # Penalize high failure rate
        base *= self.success_rate
        # Penalize high latency
        if self.avg_latency_ms > 0:
            latency_penalty = min(30.0, self.avg_latency_ms / 100.0)
            base -= latency_penalty
        return max(0.0, base)


class HealthRegistry:
    """Thread-safe registry of all provider health records."""

    def __init__(self) -> None:
        self._health: dict[str, ProviderHealth] = {}
        self._lock = threading.Lock()

    def get(self, provider_id: str) -> ProviderHealth:
        with self._lock:
            if provider_id not in self._health:
                self._health[provider_id] = ProviderHealth(provider_id)
            return self._health[provider_id]

    def get_or_create(self, provider_id: str) -> ProviderHealth:
        return self.get(provider_id)

    def all(self) -> dict[str, ProviderHealth]:
        with self._lock:
            return dict(self._health)

    def available_ids(self) -> list[str]:
        """当前可发起调用的接口（纯查询：不占用 HALF_OPEN 探针名额）。"""
        with self._lock:
            return [pid for pid, h in self._health.items() if h.would_be_available()]

    def reset(self, provider_id: str | None = None) -> None:
        with self._lock:
            if provider_id:
                self._health.pop(provider_id, None)
            else:
                self._health.clear()


# Global singleton
_health_registry = HealthRegistry()


def get_health_registry() -> HealthRegistry:
    """Get the global health registry instance."""
    return _health_registry
