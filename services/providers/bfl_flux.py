"""
services/providers/bfl_flux.py — Black Forest Labs 官方 FLUX API（文生图 + 图生图）
提交: POST https://api.bfl.ai/v1/{model}
认证: Header x-key: <key>
响应: 提交返回 {id, polling_url}；轮询 polling_url 直到 status=="Ready"，
      图片地址在 result.sample（签名 URL，10 分钟到 1 小时有效，需尽快下载）

模型与请求体（2026-12-26 对照 BFL 官方 OpenAPI、文档与发行说明）：
  · 文生图模型由 cfg["bfl_model"] 从目录选择（flux-3.1-image 默认；可选
    FLUX 3 / 3 Image Klein、FLUX.2 pro / pro-preview / max / flex、flux-pro-1.1）
  · FLUX 3 / 3.1 的 schema 为 additionalProperties=false 且没有 seed；
    参考图放 images（最多 10 张，URL 或 base64），编辑时把 aspect_ratio /
    resolution 指向首图即保持输入尺寸、未改动区域自动保留；FLUX 3 不接受
    output_format
  · FLUX.2 家族接受 seed，同一端点承担生成与编辑——编辑带 input_image
    （最多 8 张）；1.1 Pro 不接受编辑输入
  · 图生图：FLUX 3 系与 FLUX.2 [pro] 原样使用所选模型；其余 FLUX.2 与
    1.1 Pro 自动改走官方推荐的 FLUX.2 [pro] 编辑端点
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import (
    BFL_FLUX2_PRO,
    BFL_FLUX3,
    BFL_FLUX31,
    BFL_FLUX3_KLEIN,
    BFL_TXT2IMG_DEFAULT,
    BFL_TXT2IMG_MODELS,
)
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTransientError,
    classify_http_error,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    normalize_reference_image,
    wait_before_retry as _wait,
)
from services.providers._net import (
    safe_error_text as _safe_error_text,
)
from services.providers._net import (
    safe_get_image as _safe_get_image,
)

PROVIDER_INFO = {
    "id": "bfl_flux",
    "name": "💎 Black Forest Labs FLUX",
    "category": "paid",
    "config_key": "bfl_key",
    "supports_img2img": True,
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 1.0

_BASE = "https://api.bfl.ai/v1"
_TIMEOUT = 30
_MAX_POLL = 60
_POLL_INTERVAL = 2.0

# 各模型的请求体差异（BFL 官方 OpenAPI，2026-12-26 核对）
#   seed：是否接受 seed——FLUX 3 / 3.1 为 additionalProperties=false 且无此字段
#   edit_field：图生图参考图字段，FLUX 3 系为 images（列表），FLUX.2 为 input_image
#   output_format：是否接受 output_format（FLUX 3 不接受）
#   match：编辑时让输出跟随首图的 (aspect_ratio, resolution)；None = 改传宽高。
#     FLUX 3 的 aspect_ratio 没有 match_first_image，留空取 auto（同样跟随首图）
_FLUX3_RULES: dict[str, dict] = {
    BFL_FLUX31: {
        "seed": False,
        "edit_field": "images",
        "output_format": True,
        "match": ("match_first_image", "match_first_image"),
    },
    BFL_FLUX3: {"seed": False, "edit_field": "images", "output_format": False, "match": (None, "match_input")},
    BFL_FLUX3_KLEIN: {"seed": True, "edit_field": "images", "output_format": True, "match": None},
}
_FLUX2_RULE = {"seed": True, "edit_field": "input_image", "output_format": True, "match": None}


def _clamp_dims(w: int, h: int) -> tuple[int, int]:
    """钳制到 BFL 接受的范围（≥256、32 的倍数，长边 ≤1440）。"""
    cw = max(256, min(1440, round(w / 32) * 32))
    ch = max(256, min(1440, round(h / 32) * 32))
    return cw, ch


def try_bfl_flux(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("bfl_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Black Forest Labs API Key，请在「💎 付费接口配置」中填写")

    headers = {"x-key": key, "Content-Type": "application/json"}
    ref_image = cfg.get("_ref_image")  # bytes or None（图生图参考图）

    model = cfg.get("bfl_model", "").strip()
    if model not in BFL_TXT2IMG_MODELS:
        # 下拉为只读，目录外值与空值都归一化到目录默认
        if model:
            log(f"[BFL] 模型 {model!r} 不在目录，已归一化到默认 {BFL_TXT2IMG_DEFAULT}")
        model = BFL_TXT2IMG_DEFAULT
    cw, ch = _clamp_dims(w, h)
    rule = _FLUX3_RULES.get(model, _FLUX2_RULE)

    if ref_image is not None and model not in _FLUX3_RULES and model != BFL_FLUX2_PRO:
        # 编辑输入仅对 FLUX 3 系与 FLUX.2 [pro] 逐项核对过官方 schema；1.1 Pro
        # 不接受编辑输入，2-max/2-flex/2-pro-preview 未核对——图生图一律
        # 改走官方推荐的 FLUX.2 [pro] 编辑端点
        model = BFL_FLUX2_PRO

    payload: dict = {"prompt": prompt}
    if ref_image is not None:
        try:
            ref_bytes, _ = normalize_reference_image(ref_image)
        except ValueError as exc:
            raise ProviderConfigError(f"BFL 图生图参考图格式不支持：{exc}") from exc
        ref_b64 = base64.b64encode(ref_bytes).decode("ascii")
        if rule["edit_field"] == "images":
            payload["images"] = [ref_b64]
        else:
            payload["input_image"] = ref_b64
        match = rule["match"]
        if match:
            # 官方编辑指南：两项都指向首图即保持输入尺寸，未改动区域自动保留
            aspect_ratio, resolution = match
            if aspect_ratio:
                payload["aspect_ratio"] = aspect_ratio
            payload["resolution"] = resolution
            log(f"► BFL {model}  图生图（保持参考图尺寸）")
        else:
            payload["width"], payload["height"] = cw, ch
            log(f"► BFL {model}  图生图  {cw}×{ch}")
    else:
        payload["width"], payload["height"] = cw, ch
        log(f"► BFL {model}  文生图  {cw}×{ch}")
    if rule["seed"]:
        payload["seed"] = seed % 2_147_483_647
    if rule["output_format"]:
        payload["output_format"] = "png"
    if model == BFL_FLUX3:
        # 官方默认先联网检索再生成；普通创作提示词用不上，且明显更慢
        payload["grounding"] = False

    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        # 提交即可能计费：后续轮询/下载失败不得重试整笔请求
        mark_billed()
        try:
            resp = _get_session().post(f"{_BASE}/{model}", headers=headers, json=payload, timeout=_TIMEOUT)
        except requests.exceptions.ConnectionError as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 Black Forest Labs: {e}")
        _LAST_DONE[0] = time.time()

    if resp.status_code == 401:
        raise ProviderAuthError("Black Forest Labs API Key 无效")
    if resp.status_code == 402:
        raise ProviderQuotaError("Black Forest Labs 账户余额不足")
    if resp.status_code == 429:
        raise ProviderRateLimitError("Black Forest Labs 速率限制（HTTP 429），请稍后再试")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"BFL 提交失败 {resp.status_code}: {_safe_error_text(resp)}")

    try:
        j = resp.json()
        polling_url = j.get("polling_url", "")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderInvalidResponseError(f"BFL 提交响应解析失败：{exc}") from exc
    if not polling_url:
        raise ProviderInvalidResponseError(f"BFL 响应中无 polling_url：{j}")

    log(f"  任务 ID: {j.get('id', '?')}，开始轮询…")
    for i in range(_MAX_POLL):
        _wait(_POLL_INTERVAL, cfg)
        # 任务已提交并计费：轮询抖动时继续等待，而不是放弃结果
        try:
            poll_resp = _get_session().get(polling_url, headers={"x-key": key}, timeout=_TIMEOUT)
        except requests.RequestException as exc:
            log(f"    轮询 {i + 1}/{_MAX_POLL} 请求异常，继续等待: {exc}")
            continue
        if poll_resp.status_code != 200:
            log(f"    轮询 {i + 1}/{_MAX_POLL} 状态异常 {poll_resp.status_code}，继续等待…")
            continue

        try:
            pj = poll_resp.json()
        except ValueError:
            log(f"    轮询 {i + 1}/{_MAX_POLL} 响应不是 JSON，继续等待…")
            continue
        if not isinstance(pj, dict):
            log(f"    轮询 {i + 1}/{_MAX_POLL} 响应格式异常，继续等待…")
            continue
        status = pj.get("status", "")
        log(f"    轮询 {i + 1}/{_MAX_POLL}：{status}")

        if status == "Ready":
            img_url = pj.get("result", {}).get("sample", "")
            if not img_url:
                raise ProviderInvalidResponseError(f"BFL 任务完成但无图片 URL：{pj}")
            log("  下载图片中（签名 URL 仅 10 分钟有效）…")
            data = _safe_get_image(img_url, timeout=60)
            log(f"  ✓ BFL {model} 成功  {len(data) // 1024}KB")
            return data, f"BFL/{model}"

        if status in ("Error", "Failed", "Request Moderated", "Content Moderated"):
            raise ProviderInvalidResponseError(f"BFL 任务失败：{pj.get('error', status)}")
        # Pending / Processing 继续轮询

    raise ProviderTransientError("BFL 任务轮询超时（120s）")
