"""任务截止时间对接口内部同样生效。

此前截止时间只在编排层「换接口 / 重试」的间隙检查：接口一旦进入自己的
轮询或限速退避（单次 30–60 秒，轮询上限 6 分钟），180 秒的任务截止时间
就管不到它，一个任务可以跑出截止时间的两三倍。
"""

from __future__ import annotations

import importlib
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from services.generation.cancellation import Deadline
from services.generation.errors import DeadlineExceeded, GenerationCancelled, ProviderTransientError
from services.generation.orchestrator import GenerationOrchestrator
from services.generation.provider_health import get_health_registry
from services.image_service import _wrap_provider_fn
from services.providers import _net
from services.providers._net import raise_if_cancelled, safe_get_image, wait_before_retry


@pytest.fixture(autouse=True)
def _no_leftover_job_deadline():
    yield
    _net.set_job_deadline(None)


def _polling_forever():
    """提交后一直「处理中」：每轮等 5 秒，最多 200 轮（旧代码要 1000 秒）。"""

    def fn(prompt, w, h, seed, cfg, log):
        for _index in range(200):
            wait_before_retry(5, cfg)
        raise AssertionError("polling loop ran to the end")

    return fn


def _run_in_thread(target):
    """在工作线程里跑并限时：截止时间没生效时不能把测试挂上一千秒。"""
    outcome = {}

    def run():
        try:
            outcome["result"] = target()
        except BaseException as exc:  # noqa: BLE001 - 回传给主线程断言
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(8)
    return outcome, thread.is_alive()


def test_a_wait_never_sleeps_past_the_deadline():
    _net.set_job_deadline(Deadline(0.3))
    started = time.monotonic()

    with pytest.raises(DeadlineExceeded):
        wait_before_retry(30, None)

    assert time.monotonic() - started < 2.5


def test_a_wait_inside_the_remaining_time_is_untouched():
    _net.set_job_deadline(Deadline(30))
    started = time.monotonic()

    wait_before_retry(0.15, None)

    assert 0.1 < time.monotonic() - started < 2.5


def test_a_wait_is_still_interrupted_by_cancellation():
    """截止时间不改变取消通道：落在剩余时间之内的等待，取消照旧立刻打断。"""
    token = MagicMock()
    token.throw_if_cancelled.return_value = None
    token.wait.return_value = True
    _net.set_job_deadline(Deadline(30))

    with pytest.raises(GenerationCancelled):
        wait_before_retry(5, {"_cancel_check": token.throw_if_cancelled, "_cancel_wait": token.wait})
    token.wait.assert_called_once_with(5)


def test_a_wait_that_reaches_the_deadline_is_still_interruptible():
    token = MagicMock()
    token.wait.return_value = True
    _net.set_job_deadline(Deadline(30))

    with pytest.raises(GenerationCancelled):
        wait_before_retry(300, {"_cancel_wait": token.wait})
    assert 0 < token.wait.call_args[0][0] <= 30, "被截止时间截短的等待，单次入睡不该越过它"


def test_the_cancel_check_also_sees_the_deadline():
    _net.set_job_deadline(Deadline(0.1))
    time.sleep(0.2)

    with pytest.raises(DeadlineExceeded):
        raise_if_cancelled({})


def test_a_request_timeout_is_capped_by_the_time_left(monkeypatch):
    seen = {}

    def _request(self, method, url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise requests.exceptions.ReadTimeout("cut short")

    monkeypatch.setattr(requests.Session, "request", _request)
    _net.set_job_deadline(Deadline(0.4))

    with pytest.raises(requests.exceptions.ReadTimeout):
        _net._new_session().post("https://example.invalid/x", timeout=120)

    assert 0 < seen["timeout"] <= 0.6, f"请求超时没有被压到剩余时间之内：{seen['timeout']}"


def test_a_tuple_timeout_is_capped_too(monkeypatch):
    seen = {}

    def _request(self, method, url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise requests.exceptions.ReadTimeout("cut short")

    monkeypatch.setattr(requests.Session, "request", _request)
    _net.set_job_deadline(Deadline(0.4))

    with pytest.raises(requests.exceptions.ReadTimeout):
        _net._new_session().post("https://example.invalid/x", timeout=(10, 90))

    assert all(0 < part <= 0.6 for part in seen["timeout"])


def test_a_request_without_a_timeout_gets_one(monkeypatch):
    """接口没写 timeout 时请求可以无限挂住：有任务截止时间就以其为上限。"""
    seen = {}

    def _request(self, method, url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise requests.exceptions.ReadTimeout("cut short")

    monkeypatch.setattr(requests.Session, "request", _request)
    _net.set_job_deadline(Deadline(0.4))

    with pytest.raises(requests.exceptions.ReadTimeout):
        _net._new_session().get("https://example.invalid/x")
    assert 0 < seen["timeout"] <= 0.6


def test_no_request_is_sent_once_the_deadline_has_passed(monkeypatch):
    sent = []

    def _request(self, method, url, **kwargs):
        sent.append(url)
        return MagicMock(status_code=200)

    monkeypatch.setattr(requests.Session, "request", _request)
    _net.set_job_deadline(Deadline(0.1))
    time.sleep(0.2)

    with pytest.raises(DeadlineExceeded):
        _net._new_session().post("https://example.invalid/x", timeout=30)
    assert sent == []


def test_without_a_job_deadline_nothing_changes(monkeypatch):
    seen = {}

    def _request(self, method, url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise requests.exceptions.ReadTimeout("slow")

    monkeypatch.setattr(requests.Session, "request", _request)

    with pytest.raises(requests.exceptions.ReadTimeout):
        _net._new_session().post("https://example.invalid/x", timeout=120)
    assert seen["timeout"] == 120

    with pytest.raises(requests.exceptions.ReadTimeout):
        _net._new_session().post("https://example.invalid/x")
    assert seen["timeout"] is None


def test_the_job_deadline_is_cleared_when_the_task_ends():
    class _Boom(Exception):
        pass

    def fn(prompt, w, h, seed, cfg, log):
        assert _net.job_deadline() is not None, "接口里看不到任务的截止时间"
        raise _Boom

    orch = GenerationOrchestrator({"p": fn}, deadline_seconds=5)
    orch.run("a cat", 64, 64, 1, {}, log_cb=lambda _msg: None)

    assert _net.job_deadline() is None, "任务结束后截止时间残留在工作线程上"


def test_an_image_download_stops_at_the_deadline(monkeypatch):
    """图片开始下载后才到点：流式读取逐块检查，不再把剩下的字节读完。"""
    chunks = []

    def _stream():
        for index in range(6):
            time.sleep(0.2)
            chunks.append(index)
            yield b"x" * 1024

    resp = MagicMock(status_code=200, headers={"Content-Type": "image/png"})
    resp.iter_content.side_effect = lambda _size: _stream()
    resp.raise_for_status.return_value = None
    _net.set_job_deadline(Deadline(0.3))

    with patch("services.generation.downloader.secure_get", return_value=resp):
        with pytest.raises(DeadlineExceeded):
            safe_get_image("https://example.invalid/a.png")

    assert len(chunks) <= 2, f"到点之后还在继续读：{len(chunks)} 块"


def test_a_polling_provider_is_stopped_by_the_task_deadline():
    health = get_health_registry().get("polling_probe")
    failures_before = health.failures
    orch = GenerationOrchestrator(
        {"polling_probe": _wrap_provider_fn(_polling_forever(), "polling_probe")}, deadline_seconds=0.5
    )
    started = time.monotonic()

    outcome, stuck = _run_in_thread(lambda: orch.run("a cat", 64, 64, 1, {}, log_cb=lambda _msg: None))

    assert not stuck, "接口一直在轮询，任务截止时间没有传进去"
    result = outcome["result"]
    assert result.deadline_exceeded and result.image_bytes is None
    assert time.monotonic() - started < 6
    assert health.failures == failures_before, "被截止时间打断不算接口失败"


def test_a_provider_error_that_surfaces_after_the_deadline_is_the_deadline():
    """接口自己吞掉了截止异常、改报「轮询超时」：到点之后的失败不算接口的。"""
    health = get_health_registry().get("late_failure")
    failures_before = health.failures

    def fn(prompt, w, h, seed, cfg, log):
        while not _net.job_deadline().is_expired():
            time.sleep(0.05)
        raise ProviderTransientError("轮询超时")

    orch = GenerationOrchestrator({"late_failure": _wrap_provider_fn(fn, "late_failure")}, deadline_seconds=0.4)
    started = time.monotonic()

    outcome, stuck = _run_in_thread(lambda: orch.run("a cat", 64, 64, 1, {}, log_cb=lambda _msg: None))

    assert not stuck, "到点之后编排层还在退避重试"
    assert outcome["result"].deadline_exceeded
    assert time.monotonic() - started < 4
    assert health.failures == failures_before


def test_a_real_failure_after_the_deadline_is_still_reported():
    """到点不等于免责：服务端明确给出的鉴权失败照旧上报并记入健康度，
    不被「到点」盖掉——用户该看到的是「检查 Key」，而不是一句超时。"""
    from services.generation.errors import ProviderAuthError

    health = get_health_registry().get("late_auth")

    def fn(prompt, w, h, seed, cfg, log):
        while not _net.job_deadline().is_expired():
            time.sleep(0.05)
        raise ProviderAuthError("bad key")

    orch = GenerationOrchestrator({"late_auth": _wrap_provider_fn(fn, "late_auth")}, deadline_seconds=0.3)

    outcome, stuck = _run_in_thread(lambda: orch.run("a cat", 64, 64, 1, {}, log_cb=lambda _msg: None))

    assert not stuck
    result = outcome["result"]
    assert not result.deadline_exceeded
    assert isinstance(result.final_error, ProviderAuthError)
    assert health.failures > 0


def test_a_result_that_arrives_at_the_last_moment_is_delivered():
    """接口的最后一次轮询在到点前后给出了结果：不因为到点把已到手的图丢掉。"""

    def fn(prompt, w, h, seed, cfg, log):
        while _net.job_seconds_left() > 0.25:
            wait_before_retry(0.1, cfg)
        time.sleep(0.4)  # 最后一次请求慢了一点，回来时已经过了截止时间
        return b"png", "P/model"

    orch = GenerationOrchestrator({"slow_finish": _wrap_provider_fn(fn, "slow_finish")}, deadline_seconds=0.8)

    outcome, stuck = _run_in_thread(lambda: orch.run("a cat", 64, 64, 1, {}, log_cb=lambda _msg: None))

    assert not stuck
    result = outcome["result"]
    assert result.image_bytes == b"png" and not result.deadline_exceeded


@pytest.mark.parametrize(
    ("module_name", "fn_name", "keys"),
    [("modelslab", "try_modelslab", "modelslab_key"), ("dashscope_qwen", "try_dashscope_qwen", "dashscope_key")],
)
def test_real_polling_providers_stop_at_the_task_deadline(module_name, fn_name, keys):
    """提交已被受理、任务一直「处理中」：到点即停，而不是轮询满 4–6 分钟。"""
    mod = importlib.import_module(f"services.providers.{module_name}")
    accepted = MagicMock(status_code=200)
    accepted.json.return_value = (
        {"status": "processing", "id": "req1"} if module_name == "modelslab" else {"output": {"task_id": "req1"}}
    )
    pending = MagicMock(status_code=200)
    pending.json.return_value = (
        {"status": "processing"} if module_name == "modelslab" else {"output": {"task_status": "RUNNING"}}
    )
    sess = MagicMock()
    sess.post.side_effect = [accepted] + [pending] * 500
    sess.get.return_value = pending
    # 万相默认模型（wan2.7）是同步协议；wan2.5-t2i-preview 走「提交 + 轮询」
    cfg = {
        keys: "x-test",
        "dashscope_model": "wan2.5-t2i-preview",
        "paid_daily_budget_usd": 0,
        "free_overage_daily_budget_usd": 0,
    }
    orch = GenerationOrchestrator(
        {module_name: _wrap_provider_fn(getattr(mod, fn_name), module_name)}, deadline_seconds=0.6
    )
    started = time.monotonic()

    with patch(f"{mod.__name__}._get_session", return_value=sess):
        outcome, stuck = _run_in_thread(lambda: orch.run("a cat", 512, 512, 1, cfg, log_cb=lambda _msg: None))

    assert not stuck, f"{module_name} 轮询没有在截止时间停下"
    assert outcome["result"].deadline_exceeded
    assert time.monotonic() - started < 8


def test_generate_image_reports_the_deadline_to_the_user(monkeypatch):
    from services import image_service

    monkeypatch.setattr(image_service, "ALL_PROVIDERS", {"polling_probe": _polling_forever()})
    monkeypatch.setattr(image_service, "DEFAULT_ORDER", ["polling_probe"])
    monkeypatch.setattr("services.providers.FREE_PROVIDERS", {"polling_probe"})
    monkeypatch.setattr("services.providers.PROVIDER_KEYS", {"polling_probe": None})
    started = time.monotonic()

    outcome, stuck = _run_in_thread(
        lambda: image_service.generate_image("a cat", 64, 64, 1, {}, deadline_seconds=0.5, log_cb=lambda _m: None)
    )

    assert not stuck
    assert isinstance(outcome.get("error"), DeadlineExceeded)
    assert time.monotonic() - started < 6
