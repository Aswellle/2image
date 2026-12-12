"""tests/test_log_redaction.py — 凭证不得进入日志与错误提示。

以 ?key= 传 Key 的接口（如 Pollinations）遇到网络错误时，requests 的
异常文本会带上完整请求 URL；供应商的错误信息也可能回显请求里的 Key。
此前这些文本原样进入 debug.log、界面日志与错误弹窗。
"""

from __future__ import annotations

import json

import pytest
import requests

import services.logger as logger_mod
from services.generation.errors import ProviderAuthError, ProviderTransientError
from services.image_service import _known_secrets, _wrap_provider_fn
from services.logger import flush_logs, log_to_file, redact_url_secrets
from services.providers._net import redact_secrets, safe_error_text

SECRET = "sk-POLLINATIONS-SECRET-123456"
URL_WITH_KEY = f"https://image.pollinations.ai/prompt/a%20cat?width=512&key={SECRET}&model=flux"


class _Resp:
    def __init__(self, message: str):
        self._message = message
        self.status_code = 401
        self.text = json.dumps({"error": {"message": message}})

    def json(self):
        return {"error": {"message": self._message}}


# ── 纯函数 ────────────────────────────────────────────────────


def test_redact_url_secrets_masks_credential_query_values():
    assert (
        redact_url_secrets(URL_WITH_KEY) == f"https://image.pollinations.ai/prompt/a%20cat?width=512&key=***&model=flux"
    )
    assert (
        redact_url_secrets("https://a/x?token=abc&api_key=def&sig=ghi") == "https://a/x?token=***&api_key=***&sig=***"
    )
    assert redact_url_secrets("https://a/x?width=512") == "https://a/x?width=512"  # 非凭证参数不动
    assert redact_url_secrets("") == ""


def test_redact_secrets_replaces_configured_key_values():
    assert redact_secrets(f"Invalid API key: {SECRET}", (SECRET,)) == "Invalid API key: ***"
    assert redact_secrets("nothing here", (SECRET,)) == "nothing here"
    # 太短的值不参与按值替换，避免误伤普通文字
    assert redact_secrets("user abcd ended", ("abcd",)) == "user abcd ended"


def test_known_secrets_only_picks_credential_fields():
    cfg = {
        "sf_key": "sk-12345678",
        "hf_token": "hf_12345678",
        "pollinations_key": "short",  # 过短
        "language": "zh-CN-long-enough-value",
        "recraft_style": "realistic_image",
        "xai_key": 12345678,
    }
    assert _known_secrets(cfg) == ("sk-12345678", "hf_12345678")
    assert _known_secrets(None) == ()


def test_safe_error_text_redacts_echoed_request_url():
    assert safe_error_text(_Resp(f"rejected request {URL_WITH_KEY}")) == (
        "rejected request https://image.pollinations.ai/prompt/a%20cat?width=512&key=***&model=flux"
    )


# ── 日志通道 ──────────────────────────────────────────────────


def test_log_to_file_redacts_url_credentials():
    from pathlib import Path

    log_to_file(f"网络错误: HTTPSConnectionPool(url={URL_WITH_KEY})")
    flush_logs(2.0)

    text = Path(logger_mod.LOG_FILE).read_text(encoding="utf-8")  # autouse fixture 已重定向到临时目录
    assert SECRET not in text
    assert "key=***" in text


def test_ui_log_shows_redacted_text(app, tk_root):
    a, _saved = app

    a._log(f"网络错误: {URL_WITH_KEY}")
    tk_root.update()

    shown = a.content.logt.get("1.0", "end")
    assert SECRET not in shown
    assert "key=***" in shown


# ── Provider 包装层 ────────────────────────────────────────────


def _run(fn, cfg, logs):
    wrapped = _wrap_provider_fn(fn)
    with pytest.raises(Exception) as excinfo:
        wrapped("a cat", 512, 512, 7, cfg, logs.append)
    return excinfo.value


def test_provider_log_lines_are_redacted():
    logs: list = []

    def _provider(prompt, w, h, seed, cfg, log):
        log(f"    网络错误: HTTPSConnectionPool(url={URL_WITH_KEY})")
        log(f"    另一行，回显 Key: {SECRET}")
        raise ProviderTransientError("done on purpose")

    _run(_provider, {"pollinations_key": SECRET}, logs)

    assert all(SECRET not in line for line in logs), logs
    assert any("key=***" in line for line in logs)


def test_typed_provider_error_message_is_scrubbed():
    def _provider(prompt, w, h, seed, cfg, log):
        raise ProviderAuthError(f"Pollinations 地址未通过安全校验: {URL_WITH_KEY}")

    err = _run(_provider, {"pollinations_key": SECRET}, [])

    assert isinstance(err, ProviderAuthError)
    assert SECRET not in str(err)
    assert "key=***" in str(err)


def test_plain_exception_echoing_key_is_redacted_and_still_classified():
    def _provider(prompt, w, h, seed, cfg, log):
        raise ValueError(f"Invalid API key: sk-siliconflow-secret-99")

    err = _run(_provider, {"sf_key": "sk-siliconflow-secret-99"}, [])

    assert isinstance(err, ProviderAuthError)  # 分类不受脱敏影响
    assert "sk-siliconflow-secret-99" not in str(err)
    assert str(err) == "Invalid API key: ***"


def test_network_exception_text_is_redacted():
    def _provider(prompt, w, h, seed, cfg, log):
        raise requests.ConnectionError(f"Max retries exceeded with url: /prompt/a?key={SECRET}")

    err = _run(_provider, {"pollinations_key": SECRET}, [])

    assert isinstance(err, ProviderTransientError)
    assert SECRET not in str(err)


def test_pollinations_connection_error_never_logs_the_key(monkeypatch):
    """端到端：Pollinations 带 Key 请求遇网络错误时，经包装层的日志行。"""
    from unittest.mock import Mock

    import services.providers.pollinations as mod

    logs: list = []
    cfg = {"pollinations_key": SECRET, "_cancel_check": lambda: None}
    err_text = (
        "HTTPSConnectionPool(host='image.pollinations.ai', port=443): Max retries exceeded "
        f"(Caused by NewConnectionError): url: /prompt/a%20cat?width=512&key={SECRET}&model=flux"
    )
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(mod, "_get_checked", Mock(side_effect=requests.ConnectionError(err_text)))

    with pytest.raises(Exception):
        _wrap_provider_fn(mod.try_pollinations)("a cat", 512, 512, 7, cfg, logs.append)

    assert logs, "应记录网络错误日志行"
    assert all(SECRET not in line for line in logs), logs
    assert any("key=***" in line for line in logs)


def test_wrapper_tolerates_missing_logger():
    """包装层兼容 log_cb=None（部分调用方与既有测试直接这样调用）。"""

    def _provider(prompt, w, h, seed, cfg, log):
        log("some line")
        raise ProviderTransientError("stop")

    with pytest.raises(ProviderTransientError):
        _wrap_provider_fn(_provider)("p", 64, 64, 1, {}, None)
