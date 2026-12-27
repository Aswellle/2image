"""tests/test_provider_error_mapping.py — 供应商失败的归类与对外口径。

· 图片下载阶段的 HTTP 错误不再被归成「API Key 无效」
· 下载途中断连是类型化的瞬态错误
· Ideogram 安全过滤是内容策略拒绝，不是「响应无效」
· Cloudflare 429 如实报告为限速/额度用尽
· 接口更名后旧名称仍可解析；已退役接口的名称也留着
"""

from __future__ import annotations

import io
from unittest.mock import MagicMock

import pytest
import requests

from config.i18n import STRINGS
from services.generation import downloader
from services.generation.budget import PRICING_USD_PER_IMAGE
from services.generation.errors import (
    ProviderInvalidResponseError,
    ProviderPolicyError,
    ProviderRateLimitError,
    ProviderTransientError,
)
from services.image_service import _wrap_provider_fn

CDN_URL = "https://cdn.example.com/out.png"


def _http_response(status: int) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.url = CDN_URL
    resp.raw = io.BytesIO(b"")  # 真实响应带底层连接；这里给一个可关闭的占位
    resp.headers["Content-Type"] = "image/png"
    return resp


class _DroppingResponse(requests.Response):
    """读到一半断开连接的 200 响应。"""

    def __init__(self):
        super().__init__()
        self.status_code = 200
        self.url = CDN_URL
        self.raw = io.BytesIO(b"abc")
        self.headers["Content-Type"] = "image/png"

    def iter_content(self, chunk_size=1, **kwargs):
        yield b"abc"
        raise requests.ConnectionError("connection reset by peer")


# ── 图片下载 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, ProviderInvalidResponseError),  # 图片地址过期/被拒
        (404, ProviderInvalidResponseError),
        (410, ProviderInvalidResponseError),
        (429, ProviderTransientError),
        (503, ProviderTransientError),
    ],
)
def test_download_http_status_is_typed_and_not_an_auth_failure(monkeypatch, status, expected):
    monkeypatch.setattr(downloader, "secure_get", lambda session, url, **kwargs: _http_response(status))

    with pytest.raises(expected) as excinfo:
        downloader.bounded_download(CDN_URL)

    err = excinfo.value
    assert f"HTTP {status}" in str(err)
    assert err.code != "auth_failed", "生成请求已成功并计费，下载失败不能说成 Key 无效"


def test_download_auth_status_through_wrapper_does_not_open_config_dialog(monkeypatch):
    """经调度包装层后仍是 invalid_response：界面不会据此弹出「请配置 API Key」。"""
    monkeypatch.setattr(downloader, "secure_get", lambda session, url, **kwargs: _http_response(403))

    def _provider(prompt, w, h, seed, cfg, log):
        return downloader.bounded_download(CDN_URL), "P"

    with pytest.raises(ProviderInvalidResponseError) as excinfo:
        _wrap_provider_fn(_provider)("a cat", 512, 512, 7, {"sf_key": "sk-12345678"}, None)

    assert excinfo.value.code == "invalid_response"


def test_connection_lost_while_reading_is_transient(monkeypatch):
    monkeypatch.setattr(downloader, "secure_get", lambda session, url, **kwargs: _DroppingResponse())

    with pytest.raises(ProviderTransientError) as excinfo:
        downloader.bounded_download(CDN_URL)

    assert "Connection lost" in str(excinfo.value)


# ── Ideogram / Cloudflare ─────────────────────────────────────


def test_ideogram_unsafe_prompt_is_a_policy_rejection(monkeypatch):
    import services.providers.ideogram as mod

    sess = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"data": [{"is_image_safe": False}]}
    sess.post.return_value = resp
    monkeypatch.setattr(mod, "_get_session", lambda: sess)
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)

    with pytest.raises(ProviderPolicyError) as excinfo:
        mod.try_ideogram("a cat", 1024, 1024, 7, {"ideogram_key": "ik-test"}, lambda msg: None)

    assert excinfo.value.code == "policy_rejected"  # 界面据此提示「调整提示词」，而不是「稍后重试」
    assert excinfo.value.retryable is False


def _cloudflare(monkeypatch, status: int):
    import services.providers.cloudflare_ai as mod

    sess = MagicMock()
    sess.post.return_value = MagicMock(status_code=status)
    monkeypatch.setattr(mod, "_get_session", lambda: sess)
    monkeypatch.setattr(mod, "_wait", lambda seconds, cfg: None)
    logs: list = []
    return mod, sess, logs


CF_CFG = {"cf_account_id": "acc", "cf_api_token": "tok"}


def test_cloudflare_rate_limit_is_reported_as_rate_limit(monkeypatch):
    mod, sess, logs = _cloudflare(monkeypatch, 429)

    with pytest.raises(ProviderRateLimitError) as excinfo:
        mod.try_cloudflare_ai("a cat", 1024, 1024, 7, CF_CFG, logs.append)

    assert "429" in str(excinfo.value)
    assert excinfo.value.code == "rate_limited"
    assert sess.post.call_count == len(mod._CF_MODELS)  # 每个模型各试一次


def test_cloudflare_other_failures_keep_the_generic_message(monkeypatch):
    mod, _sess, _logs = _cloudflare(monkeypatch, 500)

    with pytest.raises(ProviderTransientError) as excinfo:
        mod.try_cloudflare_ai("a cat", 1024, 1024, 7, CF_CFG, lambda msg: None)

    assert "所有模型均失败" in str(excinfo.value)


# ── 对外口径 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("provider_id", "old_name", "forbidden"),
    [
        ("cloudflare_ai", "Cloudflare AI (免费1万次/天)", ("1万次", "10k")),
        # 官方已取消免费层 / 赠送额度，展示名不再承诺
        ("gemini", "Gemini Nano Banana (免费)", ("免费", "free")),
        ("modelslab", "ModelsLab (免费100次/天)", ("免费", "100")),
        ("segmind", "Segmind (注册送$5)", ("$5", "送")),
        # 官方试用是 100 次而非 1000 次
        ("bria_ai", "Bria AI Fibo (免费1000次)", ("1000",)),
        # 本接口只调用通义万相 wan 系列
        ("dashscope_qwen", "通义万相 Qwen-Image (阿里云免费额度)", ("Qwen-Image",)),
    ],
)
def test_renamed_providers_keep_legacy_aliases(provider_id, old_name, forbidden):
    from services.generation.provider_manifest import get_manifest, resolve_provider_id
    from services.providers import PROVIDER_NAMES, provider_id_for

    new_name = PROVIDER_NAMES[provider_id]
    assert resolve_provider_id(old_name) == provider_id  # 历史记录里的旧名称仍能解析
    assert resolve_provider_id(new_name) == provider_id
    assert provider_id_for(new_name) == provider_id
    assert get_manifest(provider_id).name == new_name
    assert not any(word in new_name for word in forbidden), new_name


def _text(key: str, lang: str = "zh-CN") -> str:
    return STRINGS[key][lang]


@pytest.mark.parametrize(
    "provider_id",
    ["openai_image", "minimax_image", "fal_flux", "volcengine_ark", "cloudflare_ai"],
)
def test_every_current_display_name_resolves_to_its_stable_id(provider_id):
    """显式选择付费/商业接口时，前置检查按展示名解析；解析不到会被整体跳过。"""
    from services.generation.provider_manifest import resolve_provider_id as manifest_resolve
    from services.providers import PROVIDER_NAMES, resolve_provider_id as registry_resolve

    name = PROVIDER_NAMES[provider_id]

    assert manifest_resolve(name) == provider_id
    assert registry_resolve(name) == provider_id


def test_cloudflare_copy_does_not_promise_a_fixed_image_count():
    text = _text("wz_cf_info2")
    assert "neurons" in text and "共享" in text
    assert "10~20" not in text and "张全分辨率" not in text
    # 接口菜单的链接项直接沿用向导分区标题，不再另存一份带额度说法的文案
    assert [key for key in STRINGS if key.startswith("link_") and key != "link_open_failed"] == []


def test_xai_estimate_uses_the_default_model_tier():
    """默认模型是 2.0 档，且界面多数横图尺寸会请求 2k：预算估算按官方价格矩阵的
    2.0 + 2k（$0.06）取值，不能按更便宜的基础档或 1k 档取。"""
    from config.model_catalog import XAI_IMAGE_DEFAULT

    assert "2.0" in XAI_IMAGE_DEFAULT
    assert PRICING_USD_PER_IMAGE["xai_grok"] == 0.06


# 已退役接口：模块与注册表项都已移除，名称仍要能解析回原 stable id——历史记录与
# 旧配置里存的是名称
RETIRED_PROVIDER_ALIASES = {
    "together_ai": ("Together AI (FLUX Free·免费)", "Together AI FLUX.1-schnell (按量计费)"),
    "stability_ai": ("💎 Stability AI",),
}


def test_retired_provider_names_still_resolve_to_their_ids():
    from services.generation.provider_manifest import RETIRED_PROVIDER_NAMES, resolve_provider_id
    from services.providers import ALL_PROVIDERS

    # 退役登记完整：每个退役接口都有别名，也有一个给历史费用估算用的展示名
    assert set(RETIRED_PROVIDER_ALIASES) == set(RETIRED_PROVIDER_NAMES)
    for retired, names in RETIRED_PROVIDER_ALIASES.items():
        assert retired not in ALL_PROVIDERS
        for name in names:
            assert resolve_provider_id(name) == retired, name
