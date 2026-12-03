"""提示词助手候选模型降级链回归测试（全部 mock，无网络）。"""

from __future__ import annotations

import pytest

import services.prompt_assistant as pa


class _Resp:
    def __init__(self, status_code: int, payload=None, json_error: Exception | None = None):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


def test_malformed_json_tries_next_model(monkeypatch):
    """首个模型返回畸形 JSON 时应继续尝试下一档，而不是中止整条链。"""
    monkeypatch.setattr(pa, "_SF_MODELS", ["model-a", "model-b"])
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(kwargs["json"]["model"])
        if len(calls) == 1:
            return _Resp(200, json_error=ValueError("not json"))
        return _Resp(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": "photorealistic, RAW photo, a cat on a windowsill, soft window light, 85mm lens"
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(pa.requests, "post", fake_post)
    text = pa._call_siliconflow("sk-test", "a cat", lambda _m: None)
    assert "photorealistic" in text
    assert calls == ["model-a", "model-b"]


def test_auth_error_still_aborts_chain(monkeypatch):
    """401/403 属于账号级错误，继续换模型没有意义，必须立即抛出。"""
    monkeypatch.setattr(pa, "_SF_MODELS", ["model-a", "model-b"])
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(kwargs["json"]["model"])
        return _Resp(401)

    monkeypatch.setattr(pa.requests, "post", fake_post)
    with pytest.raises(ValueError, match="API Key"):
        pa._call_siliconflow("bad-key", "a cat", lambda _m: None)
    assert calls == ["model-a"]
