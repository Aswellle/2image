"""
services/providers/fal_flux.py — fal.ai FLUX（文生图 + 图生图）
· FLUX 3.1（默认）：blackforestlabs/flux-3.1/text-to-image 与 /edit-image
· FLUX.2 Pro：fal-ai/flux-2-pro 与 /edit（指令式编辑，最多 8 张参考图）
API 均为队列提交 + 轮询模式（queue.fal.run）
Key: Header  Authorization: Key <key>

2026-12-26 对照 fal.ai 官方 queue OpenAPI 核实：
  · FLUX 3.1 的输入为 prompt / aspect_ratio（auto + 14 档预设）/ resolution
    （1k / 2k / 4k）/ output_format 等，没有 seed，也没有精确宽高；编辑端点
    edit-image 必填 prompt + image_urls，aspect_ratio 留空取 auto 时跟随首张
    参考图
  · flux-2-pro 输入为 prompt/image_size{width,height}/seed/output_format/
    safety_tolerance；edit 端点必填 prompt+image_urls，image_size 缺省 auto
  · 旧端点 flux-pro/v1.1-ultra 与 flux-general/image-to-image 仍在线但已非官方主推
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests
from config.model_catalog import FAL_FLUX2_PRO, FAL_FLUX31, FAL_IMAGE_DEFAULT
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderRateLimitError,
    ProviderTransientError,
    classify_http_error,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    nearest_aspect_ratio,
    normalize_reference_image,
    safe_error_text as _safe_error_text,
    safe_get_image as _safe_get_image,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "fal_flux",
    "name": "fal.ai FLUX 3.1 (高质量)",
    "category": "commercial",
    "config_key": "fal_key",
    "supports_img2img": True,
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 3.0  # 提交间隔
_POLL_SEC = 3.0  # 轮询间隔
_MAX_POLLS = 40  # 最多等 120s

# 模型 → 队列端点与历史记录里的展示名（fal.ai 官方 queue OpenAPI，2026-12-26 核对）
_MODELS: dict[str, dict] = {
    FAL_FLUX31: {
        "t2i": "https://queue.fal.run/blackforestlabs/flux-3.1/text-to-image",
        "i2i": "https://queue.fal.run/blackforestlabs/flux-3.1/edit-image",
        "label": "FLUX-3.1",
    },
    FAL_FLUX2_PRO: {
        "t2i": "https://queue.fal.run/fal-ai/flux-2-pro",
        "i2i": "https://queue.fal.run/fal-ai/flux-2-pro/edit",
        "label": "FLUX.2-Pro",
    },
}

# 官方 schema 的 aspect_ratio 预设（不含 auto）
_FLUX31_ASPECTS = ("21:9", "2:1", "16:9", "3:2", "7:5", "4:3", "5:4", "1:1", "4:5", "3:4", "5:7", "2:3", "9:16", "1:2")


def _clamp_dims(w: int, h: int) -> dict:
    """钳制到合理输出范围（256–2048、16 的倍数），供 image_size 使用。"""
    cw = max(256, min(2048, round(w / 16) * 16))
    ch = max(256, min(2048, round(h / 16) * 16))
    return {"width": cw, "height": ch}


def _flux31_resolution(w: int, h: int) -> str:
    """按请求的长边挑 FLUX 3.1 的分辨率档：界面最大 1920 落在 2k。"""
    long_side = max(w, h)
    if long_side >= 3200:
        return "4k"
    if long_side >= 1600:
        return "2k"
    return "1k"


def _poll_fal(request_id: str, queue_base: str, headers: dict, cfg: dict, log: Callable) -> bytes:
    """轮询 fal.ai 队列直到完成，返回图片字节。"""
    status_url = f"{queue_base}/requests/{request_id}"
    result_url = f"{queue_base}/requests/{request_id}/response"
    for i in range(_MAX_POLLS):
        _wait(_POLL_SEC, cfg)
        try:
            st = _get_session().get(status_url, headers=headers, timeout=15)
        except Exception as e:
            log(f"  轮询错误: {e}")
            continue
        if st.status_code != 200:
            continue
        try:
            status = st.json().get("status", "")
        except (ValueError, AttributeError):
            log(f"  [{i + 1}] 状态响应格式异常，继续等待…")
            continue
        log(f"  [{i + 1}] {status}")
        if status == "COMPLETED":
            # 任务已完成并计费：取结果时的网络抖动应重试，不能丢掉已付费的结果
            try:
                res = _get_session().get(result_url, headers=headers, timeout=20)
            except requests.RequestException as exc:
                log(f"  [{i + 1}] 结果获取异常，重试: {exc}")
                continue
            if res.status_code == 429 or res.status_code >= 500:
                log(f"  [{i + 1}] 结果获取失败 HTTP {res.status_code}，重试…")
                continue
            if res.status_code != 200:
                raise classify_http_error(res.status_code, f"fal.ai 结果获取失败: {res.status_code}")
            try:
                images = res.json().get("images", [])
            except (ValueError, TypeError, AttributeError) as exc:
                raise ProviderInvalidResponseError(f"fal.ai 结果解析失败: {exc}") from exc
            if not images or not isinstance(images[0], dict):
                raise ProviderInvalidResponseError("fal.ai 结果中无图片")
            img_url = images[0].get("url", "")
            if not img_url:
                raise ProviderInvalidResponseError("fal.ai 结果中无图片 URL")
            log("  下载图片中…")
            return _safe_get_image(img_url, timeout=120)
        if status in ("FAILED", "CANCELLED"):
            raise ProviderInvalidResponseError(f"fal.ai 任务失败: {status}")
    raise ProviderTransientError("fal.ai 等待超时（>120s），建议检查网络或换用其他接口")


def try_fal_flux(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("fal_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 fal.ai API Key！注册：https://fal.ai/")

    headers = {"Authorization": f"Key {key}", "Content-Type": "application/json"}
    ref_image = cfg.get("_ref_image")  # bytes or None

    model = cfg.get("fal_model", "").strip()
    if model not in _MODELS:
        # 下拉为只读，目录外值与空值都归一化到目录默认
        if model:
            log(f"[fal] 模型 {model!r} 不在目录，已归一化到默认 {FAL_IMAGE_DEFAULT}")
        model = FAL_IMAGE_DEFAULT
    spec = _MODELS[model]
    label = spec["label"]

    if ref_image is not None:
        # ── 图生图模式：对应模型的编辑端点（指令式编辑，image_urls 列表）──
        try:
            ref_bytes, ref_mime = normalize_reference_image(ref_image)
        except ValueError as exc:
            raise ProviderConfigError(f"fal.ai 图生图参考图格式不支持：{exc}") from exc
        b64 = base64.b64encode(ref_bytes).decode()
        payload = {
            "prompt": prompt,
            "image_urls": [f"data:{ref_mime};base64,{b64}"],
            "output_format": "png",
        }
        if model == FAL_FLUX31:
            # aspect_ratio 留空取 auto，跟随首张参考图
            payload["resolution"] = _flux31_resolution(w, h)
            log(f"► fal.ai FLUX 3.1  图生图（指令式编辑）  {payload['resolution']}")
        else:
            payload["seed"] = seed % 2_147_483_647
            log("► fal.ai FLUX.2 Pro  图生图（指令式编辑）")
        queue_base = spec["i2i"]
        label += "-edit"
    elif model == FAL_FLUX31:
        # ── 文生图模式：FLUX 3.1 只有比例预设与分辨率档位，没有 seed ──
        payload = {
            "prompt": prompt,
            "aspect_ratio": nearest_aspect_ratio(w, h, _FLUX31_ASPECTS),
            "resolution": _flux31_resolution(w, h),
            "output_format": "png",
        }
        log(f"► fal.ai FLUX 3.1  文生图  {payload['aspect_ratio']}  {payload['resolution']}")
        queue_base = spec["t2i"]
    else:
        # ── 文生图模式：flux-2-pro，image_size 任意宽高 ──────────────
        size = _clamp_dims(w, h)
        log(f"► fal.ai FLUX.2 Pro  文生图  {size['width']}×{size['height']}")
        payload = {
            "prompt": prompt,
            "image_size": size,
            "seed": seed % 2_147_483_647,
            "output_format": "png",
        }
        queue_base = spec["t2i"]

    # ── 提交到队列（持锁以控制提交频率）──────────────────────────
    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        # 提交即可能计费：轮询/结果下载失败不得重试整笔请求
        mark_billed()
        try:
            resp = _get_session().post(queue_base, headers=headers, json=payload, timeout=30)
        except Exception as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 fal.ai: {e}")
        _LAST_DONE[0] = time.time()

    if resp.status_code == 401:
        raise ProviderAuthError("fal.ai API Key 无效")
    if resp.status_code == 429:
        raise ProviderRateLimitError("fal.ai 速率限制，请稍后再试")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"fal.ai 返回 {resp.status_code}: {_safe_error_text(resp)}")

    try:
        request_id = resp.json().get("request_id", "")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderInvalidResponseError(f"fal.ai 提交响应解析失败: {exc}") from exc
    if not request_id:
        raise ProviderInvalidResponseError("fal.ai 未返回 request_id")
    log(f"  已提交  ID={request_id[:14]}…  等待生成…")

    # ── 轮询（锁外执行，不阻塞其他线程提交）─────────────────────
    data = _poll_fal(request_id, queue_base, headers, cfg, log)
    log(f"  ✓ fal.ai/{label} 成功  {len(data) // 1024}KB")
    return data, f"fal.ai/{label}"
