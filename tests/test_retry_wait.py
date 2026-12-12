"""
tests/test_retry_wait.py — 退避/轮询等待的上限与取消回归
─────────────────────────────────────────────────────────────
  · Retry-After 解析有本地上限，异常值不会把后台线程挂住
  · 退避等待可被用户取消立即中断，取消后不再发出下一次请求
"""

from unittest.mock import MagicMock, patch

import pytest

from services.generation.cancellation import CancellationToken
from services.generation.errors import GenerationCancelled
from services.providers._net import MAX_RETRY_WAIT, retry_after_seconds, wait_before_retry


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30", 30.0),
        (30, 30.0),
        ("  5 ", 5.0),
        ("0", 0.0),
        ("3600", MAX_RETRY_WAIT),  # 服务端返回一小时：本地封顶
        ("-5", 10.0),  # 负数非法 → 默认值
        ("soon", 10.0),  # HTTP 日期等非数字 → 默认值
        ("", 10.0),
        (None, 10.0),
        ("nan", 10.0),
        ("inf", 10.0),
    ],
)
def test_retry_after_seconds_is_bounded(value, expected):
    assert retry_after_seconds(value, default=10.0) == expected


def test_retry_after_default_never_exceeds_cap():
    assert retry_after_seconds("x", default=999.0) == MAX_RETRY_WAIT


def test_wait_without_token_sleeps_requested_seconds():
    with patch("time.sleep") as sleep:
        wait_before_retry(2.5, {})
    sleep.assert_called_once_with(2.5)
    sleep.reset_mock()
    with patch("time.sleep") as sleep:
        wait_before_retry(3.0)
    sleep.assert_called_once_with(3.0)


def test_wait_is_skipped_once_already_cancelled():
    token = CancellationToken()
    token.cancel()
    with patch("time.sleep") as sleep:
        with pytest.raises(GenerationCancelled):
            wait_before_retry(30, {"_cancel_check": token.throw_if_cancelled, "_cancel_wait": token.wait})
    sleep.assert_not_called()


def test_wait_is_interrupted_by_cancel_during_backoff():
    """退避途中点取消：立即返回，而不是等满 30 秒。"""
    token = CancellationToken()
    token.cancel()  # Event 已置位 → wait() 立即返回 True
    with patch("time.sleep") as sleep:
        with pytest.raises(GenerationCancelled):
            wait_before_retry(30, {"_cancel_check": lambda: None, "_cancel_wait": token.wait})
    sleep.assert_not_called()


def test_pollinations_honors_huge_retry_after_cap():
    import services.providers.pollinations as mod

    limited = MagicMock(status_code=429, headers={"Retry-After": "3600"})
    ok = MagicMock(status_code=200, headers={"Content-Type": "image/jpeg"})
    with (
        patch(f"{mod.__name__}._get_checked", side_effect=[limited, ok]),
        patch(f"{mod.__name__}._validate_image_url", return_value=True),
        patch(f"{mod.__name__}._read_bounded", return_value=b"x" * 4096),
        patch("time.sleep") as sleep,
    ):
        data, _used = mod.try_pollinations("a cat", 512, 512, 7, {}, lambda _m: None)
    assert data
    waits = [call.args[0] for call in sleep.call_args_list]
    assert waits, "429 后应有一次退避等待"
    assert all(seconds <= MAX_RETRY_WAIT for seconds in waits), waits


def test_gemini_cancel_during_rate_limit_wait_sends_no_second_request():
    import services.providers.gemini as mod

    token = CancellationToken()
    cfg = {"gemini_key": "gk", "_cancel_check": token.throw_if_cancelled, "_cancel_wait": token.wait}
    token.cancel()
    sess = MagicMock()
    sess.post.return_value = MagicMock(status_code=429)
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep") as sleep:
        with pytest.raises(GenerationCancelled):
            mod.try_gemini("a cat", 512, 512, 7, cfg, lambda _m: None)
    assert sess.post.call_count == 1
    assert 30 not in [call.args[0] for call in sleep.call_args_list]


def test_generate_image_injects_cancellable_wait_hook():
    """调度器把令牌的 wait 注入 cfg 副本，且不污染调用方的配置。"""
    import services.image_service as svc

    token = CancellationToken()
    cfg = {"sf_key": "sk"}

    def _provider(prompt, w, h, seed, provider_cfg, log):
        assert provider_cfg is not cfg
        assert provider_cfg["_cancel_wait"] == token.wait
        assert provider_cfg["_cancel_check"] == token.throw_if_cancelled
        assert "_cancel_wait" not in cfg
        raise svc.ProviderAuthError("stop here")

    with (
        patch.object(svc, "ALL_PROVIDERS", {"siliconflow": _provider}),
        patch.object(svc, "DEFAULT_ORDER", ["siliconflow"]),
    ):
        with pytest.raises(svc.ProviderAuthError):
            svc.generate_image("a cat", 512, 512, 7, cfg, provider_order=["siliconflow"], token=token)
