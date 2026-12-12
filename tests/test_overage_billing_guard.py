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
