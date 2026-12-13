"""
tests/test_overage_billing_guard.py — 额度型接口的计费保护回归
───────────────────────────────────────────────────────────────
覆盖：
  · 免费档超额接口与「免费额度后计费」接口在发出提交请求前声明计费状态
  · 提交后失败（超时）不再内联重试，包装层关闭 orchestrator 重试
  · 图片已生成但下载失败时，不换模型重新提交
  · 429 属于未被受理的响应，仍保留内联退避重试
"""

import base64
import importlib
from unittest.mock import MagicMock, patch

import pytest
import requests

from services.generation.errors import ProviderError, ProviderInvalidResponseError, ProviderTransientError
from services.image_service import _wrap_provider_fn
from services.providers._net import was_billed

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"x" * 2048
PNG_B64 = base64.b64encode(PNG_BYTES).decode()


def _call(fn, cfg, w=512, h=512):
    return fn("a cat", w, h, 7, cfg, lambda _msg: None)


# (模块, 入口函数, 含凭证的 cfg)——模块名与函数名都来自注册表约定
BILLABLE_CASES = [
    ("siliconflow", "try_siliconflow", {"sf_key": "sk-test"}),
    ("gemini", "try_gemini", {"gemini_key": "gk-test"}),
    ("openrouter", "try_openrouter", {"openrouter_key": "or-test"}),
    ("segmind", "try_segmind", {"segmind_key": "sg-test"}),
    ("modelslab", "try_modelslab", {"modelslab_key": "ml-test"}),
    ("together_ai", "try_together_ai", {"together_key": "tk-test"}),
    # 免费额度用尽后按量计费的接口同样适用
    ("dashscope_qwen", "try_dashscope_qwen", {"dashscope_key": "sk-test"}),
    ("bria_ai", "try_bria_ai", {"bria_key": "br-test"}),
]


@pytest.mark.parametrize(("module_name", "fn_name", "cfg"), BILLABLE_CASES)
def test_submit_timeout_is_marked_billed_and_not_retried(module_name, fn_name, cfg):
    """提交后超时：请求前已声明计费、只发一次、且 orchestrator 不得重试。"""
    mod = importlib.import_module(f"services.providers.{module_name}")
    billed_at_submit = {}

    def _post(*_args, **_kwargs):
        billed_at_submit["value"] = was_billed()
        raise requests.exceptions.ReadTimeout("read timed out")

    sess = MagicMock()
    sess.post.side_effect = _post
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderError) as excinfo:
            _call(_wrap_provider_fn(getattr(mod, fn_name)), cfg)

    assert billed_at_submit["value"] is True, "提交请求发出前必须 mark_billed()"
    assert sess.post.call_count == 1, "提交后失败不得内联重试"
    assert excinfo.value.retryable is False, "已计费的请求不得由 orchestrator 重试"


def test_modelslab_download_failure_does_not_resubmit():
    """任务已成功（可能已计费）：下载失败不能换模型再提交一笔。"""
    import services.providers.modelslab as mod

    ok = MagicMock(status_code=200)
    ok.json.return_value = {"status": "success", "output": ["https://cdn.example.com/m.png"]}
    sess = MagicMock()
    sess.post.return_value = ok
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", side_effect=ProviderTransientError("download boom")),
        patch("time.sleep"),
    ):
        with pytest.raises(ProviderInvalidResponseError):
            _call(mod.try_modelslab, {"modelslab_key": "ml-test"})
    assert sess.post.call_count == 1


def test_modelslab_submit_timeout_does_not_try_next_model():
    """提交超时意味着服务端可能已接收任务，不得继续向其余模型提交。"""
    import services.providers.modelslab as mod

    sess = MagicMock()
    sess.post.side_effect = requests.exceptions.ReadTimeout("read timed out")
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderTransientError):
            _call(mod.try_modelslab, {"modelslab_key": "ml-test"})
    assert sess.post.call_count == 1


def test_gemini_malformed_success_body_is_not_retried():
    """HTTP 200 但响应体不是 JSON：请求已计费，不得重新提交。"""
    import services.providers.gemini as mod

    resp = MagicMock(status_code=200)
    resp.json.side_effect = ValueError("Expecting value")
    sess = MagicMock()
    sess.post.return_value = resp
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderInvalidResponseError):
            _call(mod.try_gemini, {"gemini_key": "gk-test"})
    assert sess.post.call_count == 1


def test_gemini_429_still_backs_off_and_retries():
    """429 表示请求未被受理：仍应等待后重试，而不是直接判失败。"""
    import services.providers.gemini as mod

    ok = MagicMock(status_code=200)
    ok.json.return_value = {"candidates": [{"content": {"parts": [{"inlineData": {"data": PNG_B64}}]}}]}
    sess = MagicMock()
    sess.post.side_effect = [MagicMock(status_code=429), ok]
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep") as sleep:
        data, used = _call(mod.try_gemini, {"gemini_key": "gk-test"})
    assert data == PNG_BYTES and used.startswith("Gemini/")
    assert sess.post.call_count == 2
    assert sleep.called


# ── 429 与计费声明 ────────────────────────────────────────────
# 提交前就声明计费之后，「已计费 → 不可重试」的规则不能把限速一起关掉：
# 429 表示服务端拒收了请求，没有受理、没有计费

PAID_CASES = [
    ("openai_image", "try_openai_image", {"openai_key": "sk-test"}),
    ("stability_ai", "try_stability_ai", {"stability_key": "sk-test"}),
    ("replicate_flux", "try_replicate", {"replicate_key": "sk-test"}),
    ("xai_grok", "try_xai_grok", {"xai_key": "xai-test"}),
    ("ideogram", "try_ideogram", {"ideogram_key": "sk-test"}),
    ("fal_flux", "try_fal_flux", {"fal_key": "fal-test"}),
    ("recraft", "try_recraft", {"recraft_key": "sk-test"}),
    ("minimax_image", "try_minimax_image", {"minimax_key": "sk-test"}),
    ("volcengine_ark", "try_volcengine_ark", {"volcengine_key": "sk-test"}),
    ("bfl_flux", "try_bfl_flux", {"bfl_key": "sk-test"}),
    ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro", {"gemini_key": "gk-test"}),
]


def _rate_limited():
    resp = MagicMock(status_code=429)
    resp.headers = {}
    resp.text = "rate limited"
    resp.json.side_effect = ValueError("not json")
    return resp


@pytest.mark.parametrize(("module_name", "fn_name", "cfg"), BILLABLE_CASES + PAID_CASES)
def test_a_rate_limited_request_stays_retryable(module_name, fn_name, cfg):
    """每次提交都被 429 拒收：离开包装层的错误必须仍是可重试的。

    回归背景：提交前的计费声明让包装层把「全部限速」也改成不可重试，
    编排层一次限速都不退避就直接跳到下一个接口。
    """
    mod = importlib.import_module(f"services.providers.{module_name}")
    sess = MagicMock()
    sess.post.return_value = _rate_limited()
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderError) as excinfo:
            _call(_wrap_provider_fn(getattr(mod, fn_name)), cfg)

    assert excinfo.value.retryable is True, f"{type(excinfo.value).__name__} 被判成不可重试：{excinfo.value}"
    assert sess.post.call_count >= 1


# 提交被 429 拒收后自己在函数内等待并重试的接口（通义万相与 Bria 直接抛出）
INLINE_RETRY_CASES = BILLABLE_CASES[:6]


@pytest.mark.parametrize(("module_name", "fn_name", "cfg"), INLINE_RETRY_CASES)
def test_a_real_failure_after_a_rate_limited_one_is_not_retried(module_name, fn_name, cfg):
    """先被限速、随后一次提交超时：后一笔可能已被受理，整笔请求不得重试。"""
    mod = importlib.import_module(f"services.providers.{module_name}")

    def _post(*_args, **_kwargs):
        _post.calls += 1
        if _post.calls == 1:
            return _rate_limited()
        raise requests.exceptions.ReadTimeout("read timed out")

    _post.calls = 0
    sess = MagicMock()
    sess.post.side_effect = _post
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderError) as excinfo:
            _call(_wrap_provider_fn(getattr(mod, fn_name)), cfg)

    assert _post.calls >= 2, "限速后没有再提交，这个用例没有覆盖到目标路径"
    assert excinfo.value.retryable is False, "提交超时之后的失败可能已经计费，不得重试"
