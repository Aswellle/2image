"""
tests/test_provider_size_aspect.py — 尺寸映射的宽高比回归
─────────────────────────────────────────────────────────────
用户在界面选择的尺寸必须尽量反映到实际请求：分别钳制宽高会把
1920×1080 这类横图压成 1024×1024 方图；Gemini 此前完全不传尺寸信息。
"""

import base64
from unittest.mock import MagicMock, patch

import pytest

from services.providers._net import fit_size, nearest_aspect_ratio
from tests.fakes.fake_http import FakeResponse, FakeSession

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"x" * 2048
PNG_B64 = base64.b64encode(PNG_BYTES).decode()

# 界面尺寸下拉的全部选项
UI_SIZES = [
    (512, 512),
    (768, 768),
    (1024, 1024),
    (1024, 576),
    (1280, 720),
    (1920, 1080),
    (576, 1024),
    (720, 1280),
    (768, 1024),
]
LANDSCAPE = (1920, 1080)


def _ratio(w, h):
    return w / h


# ── 共享助手 ──────────────────────────────────────────────────


@pytest.mark.parametrize(("w", "h"), UI_SIZES)
def test_fit_size_preserves_aspect_ratio_step_64(w, h):
    fw, fh = fit_size(w, h, 1024, 64, 64)
    assert max(fw, fh) <= 1024
    assert fw % 64 == 0 and fh % 64 == 0
    assert abs(_ratio(fw, fh) / _ratio(w, h) - 1) < 0.03


@pytest.mark.parametrize(("w", "h"), UI_SIZES)
def test_fit_size_preserves_aspect_ratio_step_128(w, h):
    fw, fh = fit_size(w, h, 1024, 128, 128)
    assert max(fw, fh) <= 1024
    assert fw % 128 == 0 and fh % 128 == 0
    assert abs(_ratio(fw, fh) / _ratio(w, h) - 1) < 0.13


def test_fit_size_does_not_scale_small_requests_up():
    assert fit_size(512, 512, 1024, 64, 64) == (512, 512)
    assert fit_size(768, 1024, 1024, 64, 256) == (768, 1024)


def test_fit_size_respects_min_and_max_side():
    fw, fh = fit_size(1920, 1080, 1024, 64, 256)
    assert (fw, fh) == (1024, 576)
    fw, fh = fit_size(4000, 100, 1024, 64, 256)
    assert fw == 1024 and fh == 256


def test_fit_size_stays_aligned_when_max_side_is_not_a_multiple():
    """上限 1440 不是 64 的倍数：夹上限后仍须落在 64 的倍数上。"""
    fw, fh = fit_size(1920, 1080, 1440, 64, 256)
    assert fw % 64 == 0 and fh % 64 == 0
    assert fw <= 1440 and fh <= 1440
    assert abs(_ratio(fw, fh) / _ratio(1920, 1080) - 1) < 0.08


def test_nearest_aspect_ratio_picks_closest_enum():
    ratios = ("1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16")
    assert nearest_aspect_ratio(1920, 1080, ratios) == "16:9"
    assert nearest_aspect_ratio(720, 1280, ratios) == "9:16"
    assert nearest_aspect_ratio(768, 1024, ratios) == "3:4"
    assert nearest_aspect_ratio(1024, 1024, ratios) == "1:1"


# ── Gemini：文生图带宽高比 ────────────────────────────────────

GEMINI_OK = {"candidates": [{"content": {"parts": [{"inlineData": {"data": PNG_B64}}]}}]}
GEMINI_PRO = "gemini-3-pro-image"
# Nano Banana Pro 的两条入口：免费档 Gemini 下拉选 Pro，与付费档的独立入口
PRO_ENTRIES = [
    ("gemini", "try_gemini", {"gemini_model": GEMINI_PRO}),
    ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro", {}),
]


def _gemini_call(module_name, fn_name, w, h, cfg_extra=None):
    """打桩 HTTP 发一次请求，返回 session.post 的 call（URL 与请求体都在上面）。"""
    import importlib

    mod = importlib.import_module(f"services.providers.{module_name}")
    sess = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = GEMINI_OK
    sess.post.return_value = resp
    cfg = {"gemini_key": "gk", **(cfg_extra or {})}
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        getattr(mod, fn_name)("a cat", w, h, 7, cfg, lambda _m: None)
    return sess.post.call_args


def _gemini_payload(module_name, fn_name, w, h, cfg_extra=None):
    return _gemini_call(module_name, fn_name, w, h, cfg_extra).kwargs["json"]


@pytest.mark.parametrize(
    ("module_name", "fn_name"),
    [("gemini", "try_gemini"), ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro")],
)
@pytest.mark.parametrize(
    ("sizes", "expected"),
    [((720, 1280), "9:16"), ((768, 1024), "3:4"), ((1024, 576), "16:9")],
)
def test_gemini_text_to_image_sends_aspect_ratio(module_name, fn_name, sizes, expected):
    w, h = sizes
    payload = _gemini_payload(module_name, fn_name, w, h)
    assert payload["generationConfig"]["imageConfig"] == {"aspectRatio": expected}
    # 官方要求：响应模态必须同时包含 TEXT 与 IMAGE
    assert payload["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]


@pytest.mark.parametrize(
    ("module_name", "fn_name"),
    [("gemini", "try_gemini"), ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro")],
)
def test_gemini_landscape_request_resolution_tier(module_name, fn_name):
    """省略 imageSize 时 16:9 只出 1376x768（官方分辨率表），选 1920x1080 也一样。

    两条入口都升到 2K 档：官方价 Pro 的 1K 与 2K 同为 $0.134，升档不加价。
    """
    payload = _gemini_payload(module_name, fn_name, 1920, 1080)
    assert payload["generationConfig"]["imageConfig"] == {"aspectRatio": "16:9", "imageSize": "2K"}


@pytest.mark.parametrize(("w", "h"), [(1024, 1024), (1920, 1080), (720, 1280), (2048, 2048), (3840, 2160)])
def test_both_pro_entries_send_the_identical_request(w, h):
    """双入口只差预算口径：同一个尺寸经哪条入口发出的都是同一端点、同一请求体。"""
    via_free_entry, via_paid_entry = (_gemini_call(m, f, w, h, extra) for m, f, extra in PRO_ENTRIES)
    assert via_free_entry.args[0] == via_paid_entry.args[0]
    assert via_paid_entry.args[0].endswith(f"/models/{GEMINI_PRO}:generateContent")
    assert via_free_entry.kwargs["json"] == via_paid_entry.kwargs["json"]


def test_gemini_large_square_requests_2k_without_aspect_ratio():
    """方图不传宽高比，但大尺寸同样升到 2K 档。"""
    payload = _gemini_payload("gemini", "try_gemini", 2048, 2048)
    assert payload["generationConfig"]["imageConfig"] == {"imageSize": "2K"}


def test_gemini_payload_carries_no_sampling_parameters():
    """Nano Banana 3 对 temperature / topP / topK / seed 返回 HTTP 400，请求体不得携带。"""
    payload = _gemini_payload("gemini", "try_gemini", 1920, 1080, {"gemini_model": "gemini-nano-banana-3"})
    generation_config = payload["generationConfig"]
    assert not {"temperature", "topP", "topK", "seed", "top_k", "maxOutputTokens"} & set(generation_config)
    # 思考等级沿用模型默认值（NB3 为 medium），不显式下发
    assert "thinkingConfig" not in generation_config


@pytest.mark.parametrize(
    ("module_name", "fn_name"),
    [("gemini", "try_gemini"), ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro")],
)
def test_gemini_square_request_omits_image_config(module_name, fn_name):
    payload = _gemini_payload(module_name, fn_name, 1024, 1024)
    assert "imageConfig" not in payload["generationConfig"]


@pytest.mark.parametrize(
    ("module_name", "fn_name"),
    [("gemini", "try_gemini"), ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro")],
)
def test_gemini_img2img_follows_reference_image_ratio(module_name, fn_name):
    """图生图输出沿用参考图比例，不叠加文生图的宽高比配置。"""
    ref = b"\xff\xd8\xff" + b"\x00" * 64
    payload = _gemini_payload(module_name, fn_name, 1920, 1080, {"_ref_image": ref})
    assert "imageConfig" not in payload["generationConfig"]
    assert len(payload["contents"][0]["parts"]) == 2


def _gemini_with_rejections(statuses, module_name="gemini", fn_name="try_gemini"):
    """按给定状态码序列应答，返回 (图片字节, 会话 mock)。"""
    import importlib

    mod = importlib.import_module(f"services.providers.{module_name}")

    sess = MagicMock()
    responses = []
    for status in statuses:
        resp = MagicMock(status_code=status)
        if status == 200:
            resp.json.return_value = GEMINI_OK
        responses.append(resp)
    sess.post.side_effect = responses
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        data, _ = getattr(mod, fn_name)("a cat", 1920, 1080, 7, {"gemini_key": "gk"}, lambda _m: None)
    return data, sess


@pytest.mark.parametrize(("module_name", "fn_name"), [(m, f) for m, f, _ in PRO_ENTRIES])
def test_gemini_drops_resolution_tier_before_aspect_ratio(module_name, fn_name):
    """模型不认 imageSize：只撤档位降回 1K，宽高比保留。"""
    data, sess = _gemini_with_rejections([400, 200], module_name, fn_name)
    assert data == PNG_BYTES
    assert sess.post.call_count == 2
    assert sess.post.call_args.kwargs["json"]["generationConfig"]["imageConfig"] == {"aspectRatio": "16:9"}


@pytest.mark.parametrize(("module_name", "fn_name"), [(m, f) for m, f, _ in PRO_ENTRIES])
def test_gemini_falls_back_when_model_rejects_aspect_config(module_name, fn_name):
    """宽高比也被拒：撤掉整段图像配置后按模型默认比例出图。"""
    data, sess = _gemini_with_rejections([400, 400, 200], module_name, fn_name)
    assert data == PNG_BYTES
    assert sess.post.call_count == 3
    assert "imageConfig" not in sess.post.call_args.kwargs["json"]["generationConfig"]


# ── 钳制型接口：横图仍是横图 ──────────────────────────────────

URL_OK = FakeResponse(status_code=200, content=b'{"data":[{"url":"https://cdn.example.com/a.png"}]}')


def _dims_from_payload(kind, body):
    if kind == "siliconflow":
        return tuple(int(v) for v in body["image_size"].split("x"))
    if kind == "wh":
        return int(body["width"]), int(body["height"])
    if kind == "img_wh":
        return int(body["img_width"]), int(body["img_height"])
    if kind == "params":
        return body["parameters"]["width"], body["parameters"]["height"]
    if kind == "sh_params":
        return body["params"]["width"], body["params"]["height"]
    raise AssertionError(kind)


@pytest.mark.parametrize(
    ("module_name", "fn_name", "cfg", "kind"),
    [
        ("siliconflow", "try_siliconflow", {"sf_key": "sk"}, "siliconflow"),
        ("modelslab", "try_modelslab", {"modelslab_key": "mk"}, "wh"),
        ("segmind", "try_segmind", {"segmind_key": "sg"}, "img_wh"),
        ("huggingface", "try_hf_inference", {"hf_token": "hf"}, "params"),
    ],
)
def test_clamping_providers_keep_landscape_ratio(module_name, fn_name, cfg, kind):
    import importlib

    mod = importlib.import_module(f"services.providers.{module_name}")
    sess = FakeSession()
    if module_name == "huggingface":
        sess.enqueue(FakeResponse(status_code=200, content=PNG_BYTES, headers={"Content-Type": "image/png"}))
    elif module_name == "segmind":
        sess.enqueue(
            FakeResponse(
                status_code=200,
                content=b'{"image": "%s"}' % PNG_B64.encode(),
                headers={"Content-Type": "application/json"},
            )
        )
    elif module_name == "modelslab":
        sess.enqueue(
            FakeResponse(status_code=200, content=b'{"status":"success","output":["https://cdn.example.com/a.png"]}')
        )
    else:
        sess.enqueue(URL_OK)
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        # 直接返回图片字节的接口没有下载助手，create=True 让两种结构共用同一用例
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES, create=True),
        patch("time.sleep"),
    ):
        getattr(mod, fn_name)("a cat", *LANDSCAPE, 7, cfg, lambda _m: None)
    body = sess.requests[0]["json"]
    fw, fh = _dims_from_payload(kind, body)
    assert 1.55 <= _ratio(fw, fh) <= 2.05, (fw, fh)
    assert max(fw, fh) <= 1024


def test_stablehorde_keeps_landscape_ratio():
    import services.providers.stablehorde as mod

    sess = FakeSession()
    sess.enqueue_many(
        [
            # 提交前先查 /status/models 挑在线模型
            FakeResponse(status_code=200, content=b'[{"name":"stable_diffusion","count":5}]'),
            FakeResponse(status_code=202, content=b'{"id":"job-1"}'),
            FakeResponse(status_code=200, content=b'{"done":true,"wait_time":0}'),
            FakeResponse(
                status_code=200, content=b'{"generations":[{"img":"https://cdn.example.com/s.png","model":"m"}]}'
            ),
        ]
    )
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        mod.try_stablehorde("a cat", *LANDSCAPE, 7, {}, lambda _m: None)
    posts = [r for r in sess.requests if r["method"] == "POST"]
    fw, fh = _dims_from_payload("sh_params", posts[0]["json"])
    assert 1.55 <= _ratio(fw, fh) <= 2.05, (fw, fh)


def test_pollinations_keeps_landscape_ratio():
    import services.providers.pollinations as mod

    ok = MagicMock(status_code=200, headers={"Content-Type": "image/jpeg"})
    with (
        patch(f"{mod.__name__}._get_checked", return_value=ok) as get_checked,
        patch(f"{mod.__name__}._validate_image_url", return_value=True),
        patch(f"{mod.__name__}._read_bounded", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        mod.try_pollinations("a cat", *LANDSCAPE, 7, {}, lambda _m: None)
    params = get_checked.call_args.args[1]
    assert 1.7 <= _ratio(params["width"], params["height"]) <= 1.9
    assert max(params["width"], params["height"]) <= 1280
