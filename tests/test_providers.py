"""Tests for provider error handling."""

import importlib
from pathlib import Path

import pytest
import requests as _requests


def test_release_spec_collects_dynamic_provider_modules():
    spec = Path("main.spec").read_text(encoding="utf-8")

    assert "from PyInstaller.utils.hooks import collect_submodules" in spec
    assert '_provider_modules = collect_submodules("services.providers")' in spec
    assert "hiddenimports=_provider_modules" in spec


def test_gemini_missing_key_raises_valueerror():
    from services.providers.gemini import try_gemini

    with pytest.raises(ValueError, match="API Key"):
        try_gemini("test prompt", 512, 512, 42, {"gemini_key": ""}, print)


def test_openai_image_missing_key_raises_valueerror():
    from services.providers.openai_image import try_openai_image

    with pytest.raises(ValueError, match="API Key"):
        try_openai_image("test prompt", 1024, 1024, 42, {"openai_key": ""}, print)


# ── gpt-image-2 任意尺寸约束（TC gpt-image-2）───────────────────────────────
# gpt-image-2 只接受「双 16 倍数 / 长边≤3840 / 宽高比 1:3–3:1 / 0.65–8.3MP」的尺寸。
# App 提供的小尺寸与 1920x1080 等不满足约束，必须在 provider 内收敛为合法值。


def _assert_gpt2_size(s: str):
    w, h = [int(x) for x in s.split("x")]
    assert w % 16 == 0 and h % 16 == 0, f"{s}: never multiple of 16"
    assert max(w, h) <= 3840, f"{s}: long edge over 3840"
    assert 1 / 3 <= w / h <= 3, f"{s}: aspect ratio out of 1:3-3:1"
    assert 655_360 <= w * h <= 8_294_400, f"{s}: pixel count out of 0.65-8.3MP"


def test_gpt2_size_square_stays_1024():
    from services.providers.openai_image import _gpt2_size

    assert _gpt2_size(1024, 1024) == "1024x1024"


@pytest.mark.parametrize(
    "w,h", [(512, 512), (768, 768), (1024, 576), (1280, 720), (1920, 1080), (576, 1024), (720, 1280), (768, 1024)]
)
def test_gpt2_size_produces_valid_size(w, h):
    """Every size offered in the UI must be converged to a valid gpt-image-2 size."""
    from services.providers.openai_image import _gpt2_size

    _assert_gpt2_size(_gpt2_size(w, h))


@pytest.mark.parametrize("w,h", [(1024, 576), (576, 1024), (1280, 720), (720, 1280), (1920, 1080), (768, 1024)])
def test_gpt2_size_preserves_aspect_for_ui_sizes(w, h):
    """小尺寸整体等比放大，不能把 1024×576 收敛成方图。"""
    from services.providers.openai_image import _gpt2_size

    sw, sh = map(int, _gpt2_size(w, h).split("x"))
    assert abs((sw / sh) - (w / h)) < 0.05


def test_gpt2_size_clamps_extreme_edges():
    from services.providers.openai_image import _gpt2_size

    _assert_gpt2_size(_gpt2_size(5000, 5000))
    _assert_gpt2_size(_gpt2_size(200, 4000))
    # 取整后宽高比曾越过 3:1（3824×1264 = 3.025），回归锁定
    _assert_gpt2_size(_gpt2_size(5795, 1781))
    _assert_gpt2_size(_gpt2_size(1802, 5807))


def test_gpt2_size_respects_constraints():
    """目录内全家族走任意尺寸路由；尺寸输出恒满足 16 倍数与官方约束。"""
    from services.providers.openai_image import _gpt2_size

    for w, h in ((512, 512), (1344, 768), (200, 4000)):
        size = _gpt2_size(w, h)
        sw, sh = map(int, size.split("x"))
        assert sw % 16 == 0 and sh % 16 == 0
        assert max(sw, sh) <= 3840


def test_normalize_quality_maps_legacy_values():
    """DALL-E 时代的 standard/hd 必须映射到 GPT-Image 体系，避免 400。"""
    from services.providers.openai_image import _normalize_quality

    assert _normalize_quality("standard") == "medium"
    assert _normalize_quality("hd") == "high"
    assert _normalize_quality("auto") == "auto"
    assert _normalize_quality("low") == "low"


def test_siliconflow_missing_key_raises_valueerror():
    from services.providers.siliconflow import try_siliconflow

    with pytest.raises(ValueError, match="API Key"):
        try_siliconflow("test prompt", 512, 512, 42, {"sf_key": ""}, print)


# Parametrized: all providers that require a non-empty API key must raise ValueError
# when that key is absent. This enforces the provider error-contract.
# stablehorde is excluded: empty key = anonymous mode (valid usage).
_PROVIDER_KEY_CASES = [
    ("services.providers.huggingface", "try_hf_inference", {"hf_token": ""}),
    ("services.providers.cloudflare_ai", "try_cloudflare_ai", {"cf_account_id": "", "cf_api_token": ""}),
    ("services.providers.segmind", "try_segmind", {"segmind_key": ""}),
    ("services.providers.replicate_flux", "try_replicate", {"replicate_key": ""}),
    ("services.providers.stability_ai", "try_stability_ai", {"stability_key": ""}),
    ("services.providers.together_ai", "try_together_ai", {"together_key": ""}),
    ("services.providers.xai_grok", "try_xai_grok", {"xai_key": ""}),
    ("services.providers.openrouter", "try_openrouter", {"openrouter_key": ""}),
    ("services.providers.fal_flux", "try_fal_flux", {"fal_key": ""}),
    ("services.providers.ideogram", "try_ideogram", {"ideogram_key": ""}),
    ("services.providers.recraft", "try_recraft", {"recraft_key": ""}),
    ("services.providers.modelslab", "try_modelslab", {"modelslab_key": ""}),
    ("services.providers.gemini_nano_banana_pro", "try_gemini_nano_banana_pro", {"gemini_key": ""}),
    ("services.providers.minimax_image", "try_minimax_image", {"minimax_key": ""}),
    ("services.providers.dashscope_qwen", "try_dashscope_qwen", {"dashscope_key": ""}),
    ("services.providers.bfl_flux", "try_bfl_flux", {"bfl_key": ""}),
    ("services.providers.bria_ai", "try_bria_ai", {"bria_key": ""}),
]


@pytest.mark.parametrize("module,fn,cfg", _PROVIDER_KEY_CASES, ids=[c[1] for c in _PROVIDER_KEY_CASES])
def test_provider_missing_key_raises_valueerror(module, fn, cfg):
    """Every keyed provider must raise ValueError on missing/empty API key."""
    mod = importlib.import_module(module)
    func = getattr(mod, fn)
    with pytest.raises(ValueError):
        func("test prompt", 512, 512, 42, cfg, print)


def test_normalize_reference_image_converts_unsupported_formats():
    """BMP/GIF 等格式必须转成 PNG，不能套 PNG MIME 发原始字节。"""
    import io

    from PIL import Image

    from services.providers._net import normalize_reference_image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, format="BMP")
    data, mime = normalize_reference_image(buf.getvalue())
    assert mime == "image/png"
    assert data.startswith(b"\x89PNG\r\n\x1a\n")


def test_normalize_reference_image_passes_webp_through():
    import io

    from PIL import Image

    from services.providers._net import normalize_reference_image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buf, format="WEBP")
    data, mime = normalize_reference_image(buf.getvalue())
    assert mime == "image/webp"
    assert data == buf.getvalue()


def test_validate_image_url_blocks_non_https():
    from services.providers._net import validate_image_url

    assert not validate_image_url("http://cdn.example.com/test.png")
    assert not validate_image_url("ftp://cdn.example.com/test.png")
    assert not validate_image_url("")


def test_validate_image_url_blocks_literal_private_ips():
    from services.providers._net import validate_image_url

    # These must be blocked regardless of scheme — the CRITICAL test cases
    # (old implementation only blocked these via scheme check on http://, not IP logic)
    assert not validate_image_url("https://127.0.0.1/test.png")  # loopback
    assert not validate_image_url("https://10.0.0.1/test.png")  # RFC1918 private
    assert not validate_image_url("https://192.168.1.1/test.png")  # RFC1918 private
    assert not validate_image_url("https://172.16.0.1/test.png")  # RFC1918 private
    assert not validate_image_url("https://169.254.169.254/latest/")  # link-local / cloud metadata
    assert not validate_image_url("https://100.64.0.1/test.png")  # CGNAT / shared address space


def test_validate_image_url_blocks_localhost_hostname():
    from services.providers._net import validate_image_url

    # DNS names that resolve to internal IPs must be blocked (was the SSRF hole)
    assert not validate_image_url("https://localhost/test.png")


def test_validate_image_url_unresolvable_is_blocked():
    from services.providers._net import validate_image_url

    # Fail-closed: unresolvable hostnames are rejected, not allowed
    assert not validate_image_url("https://this.host.does.not.exist.invalid/x.png")


def test_validate_image_url_allows_public_cdn():
    from services.providers._net import validate_image_url
    from unittest.mock import patch
    import socket

    # Mock DNS to return a known public IP (1.1.1.1 = Cloudflare) for the CDN hostname
    mock_result = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
    with patch("services.providers._net.socket.getaddrinfo", return_value=mock_result):
        assert validate_image_url("https://cdn.example.com/test.png")


def test_validate_image_url_blocks_ipv4_mapped_ipv6_loopback():
    from services.providers._net import validate_image_url
    from unittest.mock import patch
    import socket

    # ::ffff:127.0.0.1 — IPv4-mapped loopback; must be unwrapped and blocked
    mock_result = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 443, 0, 0))]
    with patch("services.providers._net.socket.getaddrinfo", return_value=mock_result):
        assert not validate_image_url("https://cdn.example.com/img.png")


def test_validate_image_url_blocks_ipv4_mapped_ipv6_link_local():
    from services.providers._net import validate_image_url
    from unittest.mock import patch
    import socket

    # ::ffff:169.254.169.254 — cloud metadata via IPv6 literal
    mock_result = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", 443, 0, 0))]
    with patch("services.providers._net.socket.getaddrinfo", return_value=mock_result):
        assert not validate_image_url("https://metadata.internal/latest/")


def test_validate_image_url_blocks_native_ipv6_loopback():
    from services.providers._net import validate_image_url

    assert not validate_image_url("https://[::1]/img.png")


def test_validate_image_url_allows_literal_public_ip():
    from services.providers._net import validate_image_url

    # Literal public IP — no DNS lookup, tests IP-check path directly
    assert validate_image_url("https://8.8.8.8/image.png")


# ── Network-failure regression tests (P3-B) ──────────────────────────────────
# Before the fix: 13 providers caught requests.exceptions.ConnectionError without
# importing requests → NameError at exception-handling time, escaping the
# dispatcher's catch and killing the whole generation thread.
# After fix: import requests is present, so ValueError is raised instead.

_NETWORK_FAILURE_CASES = [
    ("services.providers.siliconflow", "try_siliconflow", {"sf_key": "x"}, "post"),
    ("services.providers.huggingface", "try_hf_inference", {"hf_token": "x"}, "post"),
    ("services.providers.pollinations", "try_pollinations", {}, "get"),
    ("services.providers.cloudflare_ai", "try_cloudflare_ai", {"cf_account_id": "x", "cf_api_token": "x"}, "post"),
    ("services.providers.segmind", "try_segmind", {"segmind_key": "x"}, "post"),
    ("services.providers.stablehorde", "try_stablehorde", {}, "post"),
    ("services.providers.recraft", "try_recraft", {"recraft_key": "x"}, "post"),
    ("services.providers.modelslab", "try_modelslab", {"modelslab_key": "x"}, "post"),
    ("services.providers.ideogram", "try_ideogram", {"ideogram_key": "x"}, "post"),
    ("services.providers.gemini", "try_gemini", {"gemini_key": "x"}, "post"),
    ("services.providers.openrouter", "try_openrouter", {"openrouter_key": "x"}, "post"),
    ("services.providers.together_ai", "try_together_ai", {"together_key": "x"}, "post"),
    ("services.providers.xai_grok", "try_xai_grok", {"xai_key": "x"}, "post"),
]


@pytest.mark.parametrize("module,fn,cfg,method", _NETWORK_FAILURE_CASES, ids=[c[1] for c in _NETWORK_FAILURE_CASES])
def test_provider_connection_error_not_nameerror(module, fn, cfg, method, monkeypatch):
    """A network failure must surface as ValueError/RuntimeError/TimeoutError,
    never NameError (which would indicate missing `import requests`).

    NET-004: provider 使用 thread-local `get_session()` —— 打桩点改为
    各模块导入的 `_get_session` 访问器。"""
    from unittest.mock import MagicMock, patch

    # secure_get 会先解析主机名：固定为公网 IP，避免测试触发真实 DNS
    monkeypatch.setattr("services.providers._net.resolve_public_ip", lambda host, port=443: "93.184.216.34")
    mod = importlib.import_module(module)
    func = getattr(mod, fn)
    conn_err = _requests.exceptions.ConnectionError("simulated network down")
    fake_session = MagicMock()
    getattr(fake_session, method).side_effect = conn_err
    with patch.object(mod, "_get_session", return_value=fake_session):
        with pytest.raises((ValueError, RuntimeError, TimeoutError)):
            func("test prompt", 512, 512, 42, cfg, print)


# ── safe_get_image tests (updated for bounded_download delegation) ─────────────
# safe_get_image() now delegates to bounded_download(), which validates
# Content-Type and uses streaming. Tests updated accordingly.


def _make_redirect(location: str):
    """Helper: mock response that redirects to `location`."""
    from unittest.mock import MagicMock

    r = MagicMock()
    r.status_code = 302
    r.headers = {"Location": location}
    return r


def _make_ok(content: bytes = b"image-bytes", content_type="image/png"):
    """Helper: mock response compatible with bounded_download()."""
    from unittest.mock import MagicMock

    r = MagicMock()
    r.status_code = 200
    r.content = content
    r.headers = {"Content-Type": content_type}
    r.raise_for_status = lambda: None
    # bounded_download uses iter_content for streaming
    r.iter_content = lambda chunk_size: [content] if content else []
    return r


def test_safe_get_image_happy_path():
    """safe_get_image now delegates to bounded_download (streaming + Content-Type)."""
    from unittest.mock import patch
    from services.providers import _net
    from services.providers._net import safe_get_image, SESSION

    # NET-004: safe_get_image 用 thread-local get_session()；测试中指回 SESSION 便于打桩
    with (
        patch.object(_net, "get_session", return_value=SESSION),
        patch.object(SESSION, "get", return_value=_make_ok(b"img")),
    ):
        result = safe_get_image("https://8.8.8.8/img.png")
    assert result == b"img"


def test_safe_get_image_redirect_to_private_ip_blocked(monkeypatch):
    """Redirect chain that leads to a private IP must be blocked."""
    from unittest.mock import patch
    from services.providers import _net
    from services.providers._net import safe_get_image, SESSION
    from services.generation.errors import ProviderInvalidResponseError

    monkeypatch.setattr(_net, "resolve_public_ip", lambda host, port=443: "93.184.216.34")
    responses = [_make_redirect("https://192.168.1.1/steal.png")]
    with patch.object(_net, "get_session", return_value=SESSION), patch.object(SESSION, "get", side_effect=responses):
        with pytest.raises(ProviderInvalidResponseError, match="[Bb]locked"):
            safe_get_image("https://cdn.example.com/start.png")


def test_safe_get_image_initial_invalid_url_blocked():
    """HTTP (non-HTTPS) URLs must be blocked by validate_image_url."""
    from services.providers._net import safe_get_image
    from services.generation.errors import ProviderInvalidResponseError

    with pytest.raises(ProviderInvalidResponseError, match="[Bb]locked"):
        safe_get_image("http://example.com/img.png")


def test_pollinations_disabled_raises_config_error():
    from services.generation.errors import ProviderConfigError
    from services.providers.pollinations import try_pollinations

    with pytest.raises(ProviderConfigError):
        try_pollinations("x", 512, 512, 1, {"pollinations_enabled": False}, lambda s: None)


def test_pollinations_redirect_target_is_validated_before_request(monkeypatch):
    """重定向逐跳校验：指向内网的 Location 不得被请求。"""
    from unittest.mock import MagicMock

    import services.providers.pollinations as poll
    from services.generation.errors import ProviderInvalidResponseError

    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        resp = MagicMock()
        resp.status_code = 302
        resp.headers = {"Location": "http://127.0.0.1/evil"}
        resp.close = MagicMock()
        return resp

    session = MagicMock()
    session.get.side_effect = fake_get
    monkeypatch.setattr(poll, "_get_session", lambda: session)
    monkeypatch.setattr("services.providers._net.resolve_public_ip", lambda host, port=443: "93.184.216.34")

    with pytest.raises(ProviderInvalidResponseError):
        poll._get_checked("https://image.pollinations.ai/prompt/x", {})
    assert len(calls) == 1
