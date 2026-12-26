"""
services/providers/recraft.py — Recraft V4.1 / V4.1 Flash V2 / V3
设计/插画/品牌VI首选，OpenAI 兼容接口。
API: POST https://external.api.recraft.ai/v1/images/generations
Key: Header  Authorization: Bearer <key>

2026-12-26 对照 Recraft 官方 API 文档（模型总览 / 端点 / 尺寸附录）：
  · 官方默认模型是 recraftv4_1（$0.035/张）；recraftv4_1_flash_v2 为 2026-11
    发布的极速廉价款（$0.007/张，仅光栅、无风格）；recraftv3 为上一代，仍可用
  · V4.1 不支持按名指定的 curated style、negative_prompt 与 text_layout，
    这些只属于 V2 / V3——给 V4.1 带 style 属于越界参数
  · size 用 "宽:高" 比例格式对所有模型通用（官方推荐）；精确 "WxH" 必须取自
    各模型自己的尺寸表，V3 表里的值对 V4.1 会被直接拒绝
  · random_seed 所有模型通用
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import RECRAFT_DEFAULT, RECRAFT_MODELS, RECRAFT_V3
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
)
from services.providers._net import (
    safe_error_text as _safe_error_text,
)
from services.providers._net import (
    safe_get_image as _safe_get_image,
)

PROVIDER_INFO = {
    "id": "recraft",
    "name": "Recraft V4.1 (设计/插画)",
    "category": "commercial",
    "config_key": "recraft_key",
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0

# 官方尺寸附录列出的 14 个宽高比（w:h 对所有模型通用，各模型按自己的像素表出图）
_RATIOS = ("1:1", "2:1", "1:2", "3:2", "2:3", "4:3", "3:4", "5:4", "4:5", "6:10", "14:10", "10:14", "16:9", "9:16")

# curated style 只属于 V2 / V3；V4.1 与 Flash V2 不接受
_CURATED_STYLES = ("realistic_image", "digital_illustration", "vector_illustration")


def _best_size(w: int, h: int) -> str:
    return nearest_aspect_ratio(w, h, _RATIOS)


def try_recraft(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("recraft_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Recraft API Key！注册：https://www.recraft.ai/")

    model = cfg.get("recraft_model", "").strip()
    if model not in RECRAFT_MODELS:
        # 下拉为只读，目录外值与空值都归一化到目录默认
        if model:
            log(f"[Recraft] 模型 {model!r} 不在目录，已归一化到默认 {RECRAFT_DEFAULT}")
        model = RECRAFT_DEFAULT
    size = _best_size(w, h)
    body = {
        "prompt": prompt,
        "n": 1,
        "size": size,
        "model": model,
        "random_seed": seed % 2_147_483_647,
    }
    used = f"Recraft/{model}"
    if model == RECRAFT_V3:
        style = cfg.get("recraft_style", "realistic_image")
        if style not in _CURATED_STYLES:
            log(f"[Recraft] 未知风格 {style!r}，回落 realistic_image")
            style = "realistic_image"
        body["style"] = style
        used = f"Recraft/{model}-{style}"
        log(f"► Recraft {model}  比例={size}  风格={style}")
    else:
        log(f"► Recraft {model}  比例={size}")

    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        # 提交即可能计费：下载/解析失败不得重试整笔请求
        mark_billed()
        try:
            resp = _get_session().post(
                "https://external.api.recraft.ai/v1/images/generations",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=120,
            )
        except requests.exceptions.ConnectionError as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 Recraft: {e}")
        _LAST_DONE[0] = time.time()

    log(f"  状态: {resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("Recraft API Key 无效")
    if resp.status_code == 429:
        raise ProviderRateLimitError("Recraft 速率限制（HTTP 429）")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"Recraft 返回 {resp.status_code}: {_safe_error_text(resp)}")

    try:
        data = resp.json().get("data", [])
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderInvalidResponseError(f"Recraft 响应解析失败: {exc}") from exc
    if not data or not isinstance(data[0], dict):
        raise ProviderInvalidResponseError("Recraft 返回数据为空或格式异常")

    img_url = data[0].get("url", "")
    if img_url:
        image_bytes = _safe_get_image(img_url, timeout=60)
        log(f"  ✓ Recraft {model} 成功（URL）{len(image_bytes) // 1024}KB")
        return image_bytes, used

    b64 = data[0].get("b64_json", "")
    if b64:
        try:
            img = base64.b64decode(b64)
        except (ValueError, TypeError) as exc:
            raise ProviderInvalidResponseError(f"Recraft base64 解码失败: {exc}") from exc
        log(f"  ✓ Recraft {model} 成功（base64）{len(img) // 1024}KB")
        return img, used

    raise ProviderInvalidResponseError("Recraft 响应中无图片数据")
