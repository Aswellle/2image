"""tests/test_health_probe.py — HALF_OPEN 探针名额的占用与归还回归。

熔断器在 HALF_OPEN 下只放行一个探针。编排器的 is_available 查询会占用
这个名额，只有成败结论才结算；取消、缺实现等中途退出的路径此前不归还，
HALF_OPEN 又没有超时出口——一次取消就会让该接口整段会话被跳过。
"""

from __future__ import annotations

import threading
import time
from unittest.mock import patch

import pytest

from config.i18n import _
from services.generation.errors import GenerationCancelled, ProviderAuthError, ProviderTransientError
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.provider_health import HealthRegistry, HealthState, ProviderHealth, get_health_registry
from services.generation.retry_policy import RetryPolicy
from services.providers import display_name_for

PID = "probe_provider"


@pytest.fixture
def half_open():
    """全局注册表里把 PID 推到 HALF_OPEN；用例结束后清掉，不污染其他测试。

    冷却期按熔断那一刻的 COOLDOWN_SECONDS 计算。先设 10ms 再断言 OPEN 会和
    读状态赛跑（机器慢一点读到时已经转入 HALF_OPEN），所以用足够长的冷却
    熔断、断言 OPEN，再把到期时刻拨到过去得到 HALF_OPEN——不靠 sleep 赌时序。
    """
    reg = get_health_registry()
    reg.reset(PID)
    h = reg.get(PID)
    h.COOLDOWN_SECONDS = 60.0
    for _ in range(h.OPEN_THRESHOLD):
        h.record_failure("transient")
    assert h.state == HealthState.OPEN
    with h._lock:
        h.cooldown_until = time.monotonic() - 1.0
    assert h.state == HealthState.HALF_OPEN
    yield h
    reg.reset(PID)


def _run(fn=None, token=None, order=None, retry_policy=None, status_cb=None):
    providers = {} if fn is None else {PID: fn}
    orch = GenerationOrchestrator(providers=providers, retry_policy=retry_policy or RetryPolicy(max_attempts=1))
    return orch.run("a cat", 512, 512, 7, {}, token=token, provider_order=order or [PID], status_cb=status_cb)


def _ok(prompt, w, h, seed, cfg, log):
    return b"img", "Probe"


class _CancelOnSecondCheck:
    """第一次检查通过（循环顶部），第二次（进入尝试前）抛取消。"""

    def __init__(self):
        self.calls = 0

    def throw_if_cancelled(self):
        self.calls += 1
        if self.calls >= 2:
            raise GenerationCancelled("cancelled")


# ── 纯查询不占名额 ────────────────────────────────────────────


def test_available_ids_does_not_consume_probe_slot(half_open):
    reg = get_health_registry()
    assert PID in reg.available_ids()
    assert PID in reg.available_ids()  # 查询两次都应可用
    assert half_open.is_available is True


def test_would_be_available_reports_without_reserving(half_open):
    assert half_open.would_be_available() is True
    assert half_open.is_available is True  # 前一次查询没有占用名额
    assert half_open.is_available is False  # 唯一名额已被占用


def test_release_probe_outside_half_open_is_noop():
    h = get_health_registry().get("probe_healthy")
    try:
        h.release_probe()
        assert h.state == HealthState.HEALTHY
        assert h.is_available is True
    finally:
        get_health_registry().reset("probe_healthy")


# ── 编排器中途退出必须归还 ───────────────────────────────────


def test_cancelled_probe_releases_slot(half_open):
    def _cancelled(prompt, w, h, seed, cfg, log):
        raise GenerationCancelled("user cancel")

    result = _run(_cancelled)
    assert result.cancelled is True
    assert half_open.state == HealthState.HALF_OPEN
    assert half_open.is_available is True  # 名额已归还，可以再次探测


def test_cancel_between_reservation_and_first_attempt_releases_slot(half_open):
    with pytest.raises(GenerationCancelled):
        _run(_ok, token=_CancelOnSecondCheck())
    assert half_open.is_available is True


def test_missing_provider_implementation_releases_slot(half_open):
    result = _run(fn=None)
    assert result.image_bytes is None
    assert half_open.is_available is True


def test_retryable_failure_settles_probe_without_underflow(half_open):
    calls = []

    def _flaky(prompt, w, h, seed, cfg, log):
        calls.append(1)
        raise ProviderTransientError("boom")

    with patch("services.generation.retry_policy.time.sleep"):
        result = _run(_flaky, retry_policy=RetryPolicy(max_attempts=2))
    assert len(calls) == 2
    assert result.image_bytes is None
    # 失败结论已结算：重新熔断，探针计数归零而不是被减成负数
    assert half_open.state == HealthState.OPEN
    assert half_open._half_open_probes == 0


# ── 成败结论照常结算 ──────────────────────────────────────────


def test_successful_probe_restores_healthy(half_open):
    result = _run(_ok)
    assert result.image_bytes == b"img"
    assert half_open.state == HealthState.HEALTHY
    assert half_open.is_available is True


def test_failed_probe_reopens_circuit(half_open):
    def _auth(prompt, w, h, seed, cfg, log):
        raise ProviderAuthError("bad key")

    result = _run(_auth)
    assert result.image_bytes is None
    assert half_open.state == HealthState.OPEN
    assert half_open.is_available is False


# ── 状态栏文案 ────────────────────────────────────────────────


def test_status_messages_use_display_name_not_internal_id(monkeypatch):
    reg = get_health_registry()
    monkeypatch.setattr("services.providers.display_name_for", lambda pid: "显示名" if pid == PID else pid)
    statuses: list[str] = []

    def _auth(prompt, w, h, seed, cfg, log):
        raise ProviderAuthError("bad key")

    try:
        _run(_auth, status_cb=statuses.append)
    finally:
        reg.reset(PID)

    assert _("status_provider_attempt", provider="显示名", attempt=1) in statuses
    assert _("status_provider_failed", provider="显示名") in statuses
    assert not any(PID in s for s in statuses)


def test_real_provider_status_carries_display_name():
    """真实注册表 id 在状态栏里显示为界面名称，而不是内部标识。"""
    statuses: list[str] = []
    reg = get_health_registry()

    def _auth(prompt, w, h, seed, cfg, log):
        raise ProviderAuthError("bad key")

    try:
        orch = GenerationOrchestrator(providers={"siliconflow": _auth}, retry_policy=RetryPolicy(max_attempts=1))
        orch.run("a cat", 512, 512, 7, {}, provider_order=["siliconflow"], status_cb=statuses.append)
    finally:
        reg.reset("siliconflow")

    name = display_name_for("siliconflow")
    assert name != "siliconflow"
    assert _("status_provider_attempt", provider=name, attempt=1) in statuses
    assert _("status_provider_failed", provider=name) in statuses


def test_health_registry_available_ids_filters_open():
    reg = HealthRegistry()
    reg.get("ok")
    h = reg.get("down")
    for _ in range(h.OPEN_THRESHOLD):
        h.record_failure("transient")
    assert reg.available_ids() == ["ok"]


# ── 名额归属：只能由占用它的线程归还 ──────────────────────────


def _run_in_thread(target):
    outcome = {}

    def run():
        try:
            outcome["result"] = target()
        except BaseException as exc:  # noqa: BLE001 - 回传给主线程断言
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def _trip(health):
    """把接口推到 OPEN，再让冷却到期进入 HALF_OPEN。

    冷却期按熔断那一刻的 COOLDOWN_SECONDS 算：调用方常设 10ms，断言 OPEN
    就会和读状态赛跑。这里熔断时用足够长的冷却，断言 OPEN 之后再把到期
    时刻拨到过去，最后恢复调用方的冷却设置。
    """
    cooldown = health.COOLDOWN_SECONDS
    health.COOLDOWN_SECONDS = 60.0
    for _ in range(health.OPEN_THRESHOLD):
        health.record_failure("transient")
    assert health.state == HealthState.OPEN
    health.COOLDOWN_SECONDS = cooldown
    with health._lock:
        health.cooldown_until = time.monotonic() - 1.0
    assert health.state == HealthState.HALF_OPEN


def test_a_request_admitted_while_healthy_cannot_free_the_probe_slot():
    """接口还健康时进来的请求，中途退出时不能替正在探测的请求归还名额。"""
    pid = "owner_probe"
    reg = HealthRegistry()
    health = reg.get(pid)
    health.COOLDOWN_SECONDS = 0.01
    admitted = threading.Event()
    let_old_exit = threading.Event()
    probing = threading.Event()
    let_probe_finish = threading.Event()

    def old_request(prompt, w, h, seed, cfg, log):
        admitted.set()
        let_old_exit.wait(5)
        raise GenerationCancelled("user cancel")  # 没有成败结论

    def probe(prompt, w, h, seed, cfg, log):
        probing.set()
        let_probe_finish.wait(5)
        return b"img", "Probe"

    def run(fn):
        orch = GenerationOrchestrator({pid: fn}, retry_policy=RetryPolicy(max_attempts=1))
        return orch.run("a cat", 64, 64, 1, {}, provider_order=[pid])

    with patch("services.generation.orchestrator.get_health_registry", return_value=reg):
        old_thread, old = _run_in_thread(lambda: run(old_request))
        assert admitted.wait(5)
        _trip(health)
        probe_thread, probe_outcome = _run_in_thread(lambda: run(probe))
        assert probing.wait(5)

        let_old_exit.set()
        old_thread.join(5)
        assert old["result"].cancelled is True  # 旧请求已退出，走过了「归还名额」
        try:
            assert health.would_be_available() is False, "旧请求把别人的探针名额还掉了"
            assert health.is_available is False, "HALF_OPEN 同时放进了两个探针"
        finally:
            let_probe_finish.set()
            probe_thread.join(5)

    assert probe_outcome["result"].image_bytes == b"img"
    assert health.state == HealthState.HEALTHY


def test_release_probe_from_a_thread_that_holds_nothing_is_noop():
    health = HealthRegistry().get("owner_release")
    health.COOLDOWN_SECONDS = 0.01
    _trip(health)
    taken = threading.Event()
    let_holder_release = threading.Event()

    def holder():
        assert health.is_available is True
        taken.set()
        let_holder_release.wait(5)
        health.release_probe()  # 没有成败结论：占用者自己归还

    thread, outcome = _run_in_thread(holder)
    assert taken.wait(5)
    try:
        health.release_probe()  # 主线程没有占用名额
        assert health.would_be_available() is False
    finally:
        let_holder_release.set()
        thread.join(5)

    assert "error" not in outcome
    assert health.would_be_available() is True


def test_a_verdict_landing_between_state_read_and_take_cannot_strand_the_slot():
    """读到 HALF_OPEN 与占用名额之间，别的请求的失败把接口重新熔断：
    名额不能被占在 OPEN 状态上——HALF_OPEN 没有超时出口，那样冷却期满
    之后接口永远探测不了。"""

    class _ReopenedWhileChecking(ProviderHealth):
        armed = False
        fired = False

        @property
        def state(self):
            current = super().state
            if self.armed and current == HealthState.HALF_OPEN and not self.fired:
                self.fired = True
                self.record_failure("transient")  # 并发请求的失败结论
            return current

    health = _ReopenedWhileChecking("owner_race")
    health.COOLDOWN_SECONDS = 0.01
    _trip(health)

    health.armed = True
    granted = health.is_available
    health.armed = False
    assert granted is True
    health.release_probe()
    time.sleep(0.03)

    assert health.state == HealthState.HALF_OPEN
    assert health.would_be_available() is True, "名额被占在了 OPEN 状态上，之后还不掉"


def test_concurrent_verdicts_and_releases_never_leave_a_stale_slot():
    """并发下的不变量：熔断 → 冷却期满之后，接口必须还能被探测。"""
    health = HealthRegistry().get("owner_churn")
    health.COOLDOWN_SECONDS = 0.0
    stop = threading.Event()

    def churn():
        while not stop.is_set():
            if health.is_available:
                health.release_probe()
            health.record_failure("transient")

    threads = [threading.Thread(target=churn, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    stop.set()
    for thread in threads:
        thread.join(5)

    for _ in range(health.OPEN_THRESHOLD):
        health.record_failure("transient")
    time.sleep(0.05)
    assert health.state == HealthState.HALF_OPEN
    assert health.would_be_available() is True
