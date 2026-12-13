"""
services/generation/orchestrator.py — Task-level generation orchestrator
────────────────────────────────────────────────────────────────────────
Replaces the linear fallback loop in image_service.generate_image()
with a structured orchestrator that:
  - Respects CancellationToken and Deadline
  - Uses RetryPolicy for provider-level retries
  - Tracks ProviderHealth for circuit-breaking
  - Classifies errors via ProviderError taxonomy
  - Only falls back on fallback=True errors
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from config.i18n import _
from services.generation.cancellation import CancellationToken, Deadline
from services.generation.errors import (
    GenerationCancelled,
    ProviderError,
    ProviderTransientError,
    format_error_record,
)
from services.generation.metrics import get_metrics_collector
from services.generation.provider_health import get_health_registry
from services.generation.retry_policy import RetryPolicy, get_retry_policy

log = logging.getLogger(__name__)


@dataclass
class OrchestratorResult:
    """Result of an orchestration attempt."""

    image_bytes: bytes | None = None
    provider_id: str | None = None
    provider_display: str | None = None
    attempts: int = 0
    errors: list[str] | None = None
    duration_ms: float = 0.0
    cancelled: bool = False
    deadline_exceeded: bool = False
    final_error: Exception | None = None  # 最后一个真实失败（ProviderError 优先）

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


class GenerationOrchestrator:
    """
    Orchestrates image generation across multiple providers.

    Usage::

        orch = GenerationOrchestrator(
            providers={"siliconflow": fn1, "gemini": fn2},
            retry_policy=RetryPolicy(max_attempts=2),
        )
        result = orch.run("a cat", 1024, 1024, 42, cfg, log_cb=print)
    """

    def __init__(
        self,
        providers: dict[str, Callable],
        retry_policy: RetryPolicy | None = None,
        deadline_seconds: float = 180.0,
    ) -> None:
        self.providers = providers
        self.retry_policy = retry_policy or get_retry_policy("default")
        self.deadline_seconds = deadline_seconds

    def run(
        self,
        prompt: str,
        width: int,
        height: int,
        seed: int,
        cfg: dict,
        log_cb: Callable[[str], None] | None = None,
        status_cb: Callable[[str], None] | None = None,
        token: CancellationToken | None = None,
        provider_order: list[str] | None = None,
    ) -> OrchestratorResult:
        """
        Try providers in order until success or exhaustion.
        """
        result = OrchestratorResult()
        deadline = Deadline(self.deadline_seconds)
        health_reg = get_health_registry()

        order = list(self.providers.keys()) if provider_order is None else provider_order
        start_time = time.monotonic()
        metrics = get_metrics_collector()
        from services.providers import display_name_for

        final_error: Exception | None = None  # 任务级：最后一个真实失败（跨 provider）

        for provider_id in order:
            # Check cancellation/deadline before each provider
            if token:
                token.throw_if_cancelled()
            if deadline.is_expired():
                result.deadline_exceeded = True
                break

            # Skip unhealthy providers
            health = health_reg.get(provider_id)
            if not health.is_available:
                msg = f"Skipping {provider_id} (state={health.state})"
                log.debug(msg)
                if log_cb:
                    log_cb(f"⏭ {msg}")
                continue

            # is_available 在 HALF_OPEN 下占用唯一的探针名额，只有成败结论
            # （record_success / record_failure）才会结算它。取消、截止时间
            # 到点等中途退出的路径必须归还名额：HALF_OPEN 没有超时出口，
            # 名额一旦泄漏，该接口在本次会话内再也不会被尝试。
            settled = False
            last_error: Exception | None = None
            try:
                fn = self.providers.get(provider_id)
                if fn is None:
                    continue

                # Try this provider with retries
                for attempt in range(1, self.retry_policy.max_attempts + 1):
                    if token:
                        token.throw_if_cancelled()
                    if deadline.is_expired():
                        result.deadline_exceeded = True
                        break

                    msg = f"[{provider_id}] attempt {attempt}/{self.retry_policy.max_attempts}"
                    if status_cb:
                        status_cb(_("status_provider_attempt", provider=display_name_for(provider_id), attempt=attempt))

                    if log_cb:
                        log_cb(f"=== {msg} ===")

                    ps = time.monotonic()
                    try:
                        # Support both callables and objects with .generate()
                        if callable(fn):
                            image_bytes, used_provider = fn(prompt, width, height, seed, cfg, log_cb)
                        else:
                            image_bytes, used_provider = fn.generate(prompt, width, height, seed, cfg, log_cb)
                        latency_ms = (time.monotonic() - ps) * 1000

                        settled = True
                        health.record_success(latency_ms)
                        metrics.record(provider_id, True, latency_ms)
                        result.image_bytes = image_bytes
                        # 权威身份用注册表 stable id（provider 返回的展示串可能
                        # 带 "/模型名" 后缀，预算/健康度/路由都按 stable id 查表）
                        result.provider_id = provider_id
                        result.provider_display = used_provider
                        result.attempts += 1
                        result.duration_ms = (time.monotonic() - start_time) * 1000

                        if log_cb:
                            # 结果已经拿到：写日志的回调出错不能让它变成一次
                            # 接口失败（那会记录失败并重新请求一次）
                            try:
                                log_cb(f"✓ {provider_id} 成功 ({latency_ms:.0f}ms)")
                            except Exception:
                                pass
                        return result

                    except GenerationCancelled:
                        result.cancelled = True
                        if log_cb:
                            log_cb("✗ 用户取消")
                        return result

                    except ProviderError as exc:
                        result.attempts += 1
                        last_error = exc
                        final_error = exc
                        metrics.record(provider_id, False, (time.monotonic() - ps) * 1000, exc.code)
                        # provider 内本地 raise 不带来源（_net 出口才有），
                        # 这里以编排器已知的管理 ID 兜底填充
                        if not getattr(exc, "provider", None):
                            exc.provider = provider_id
                        settled = True
                        health.record_failure(exc.code)
                        error_msg = f"[{provider_id}] {exc.code}: {exc}"
                        result.errors.append(error_msg)

                        if log_cb:
                            # 结构化记录：code/provider/detail/next 一行可检索，
                            # next 为按错误码映射的用户下一步指引
                            log_cb(f"✗ {format_error_record(exc)}")

                        if not exc.retryable:
                            # Don't retry this provider, move to next
                            if status_cb:
                                status_cb(_("status_provider_failed", provider=display_name_for(provider_id)))
                            break

                        # Retryable: apply backoff then retry
                        if attempt < self.retry_policy.max_attempts:
                            retry_after = getattr(exc, "retry_after", None)
                            interrupted = self.retry_policy.interruptible_sleep(attempt, token, retry_after)
                            if interrupted:
                                result.cancelled = True
                                raise GenerationCancelled("Cancelled during retry wait")

                    except Exception as exc:
                        # Unknown error — classify as transient
                        result.attempts += 1
                        mapped = ProviderTransientError(f"{type(exc).__name__}: {exc}", provider=provider_id)
                        final_error = mapped
                        metrics.record(provider_id, False, (time.monotonic() - ps) * 1000, mapped.code)
                        settled = True
                        health.record_failure(mapped.code)
                        error_msg = f"[{provider_id}] unexpected: {exc}"
                        result.errors.append(error_msg)

                        if log_cb:
                            log_cb(f"✗ {format_error_record(mapped)}")

                        if attempt < self.retry_policy.max_attempts:
                            interrupted = self.retry_policy.interruptible_sleep(attempt, token)
                            if interrupted:
                                result.cancelled = True
                                raise GenerationCancelled("Cancelled during retry wait")

                if result.deadline_exceeded or result.cancelled:
                    break

                # Honor the fallback=False contract: a caller error (e.g.
                # invalid request) would fail identically on every provider,
                # so stop the chain instead of burning the whole registry.
                if last_error is not None and not getattr(last_error, "fallback", True):
                    if log_cb:
                        log_cb(f"⏹ {last_error.code} — 请求本身无效，停止尝试其他接口")
                    break
            finally:
                if not settled:
                    health.release_probe()

        # All providers exhausted
        result.duration_ms = (time.monotonic() - start_time) * 1000

        # 任务收尾总结：全链失败时给出最终错误码与下一步指引，
        # 用户不需要翻中间的逐次尝试记录就知道该怎么办。
        if final_error is not None:
            result.final_error = final_error
            if log_cb and not result.cancelled:
                log_cb(f"✗ 全部接口尝试失败 —— {format_error_record(final_error)}")

        return result
