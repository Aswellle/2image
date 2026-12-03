"""
services/providers/recraft.py — Recraft v3 / v4.1
设计/插画/品牌VI首选，OpenAI 兼容接口，支持写实/插画/矢量多风格。
API: POST https://external.api.recraft.ai/v1/images/generations
Key: Header  Authorization: Bearer <key>

风格(recraft_style)可选值：
  realistic_image      — 写实摄影（默认，适合商业图）
  digital_illustration — 数字插画（适合小红书/封面）
  vector_illustration  — 矢量插画（适合品牌/图标）

UPGRADE 2026-11：官方 API 默认 model 即 recraftv4_1（V4.1 于
2026-02-17 GA、05-14 迭代；文档示例与「不传 model 时的默认值」均为
recraftv4_1），默认随之切换；v3 未弃用，cfg["recraft_model"] 可切回
recraftv3。注意 inpainting/outpainting/replace-background 等操作官方
仍要求 v3——本 provider 只做文生图，不受影响。
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import RECRAFT_DEFAULT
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
)
from services.providers._net import (
    safe_error_text as _safe_error_text,
)
from services.providers._net import (
    safe_get_image as _safe_get_image,
)

PROVIDER_INFO = {
    "id": "recraft",
    "name": "Recraft v3/v4 (设计/插画)",
    "category": "commercial",
    "config_key": "recraft_key",
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0

# 支持的输出尺寸（选最接近的）
_SIZES = [
    ((1024, 1024), "1024x1024"),
    ((1365, 1024), "1365x1024"),
    ((1024, 1365), "1024x1365"),
    ((1536, 1024), "1536x1024"),
    ((1024, 1536), "1024x1536"),
    ((1820, 1024), "1820x1024"),
    ((1024, 1820), "1024x1820"),
]


def _best_size(w: int, h: int) -> str:
    r = w / max(h, 1)
    return min(_SIZES, key=lambda x: abs(x[0][0] / x[0][1] - r))[1]


def try_recraft(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("recraft_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Recraft API Key！注册：https://www.recraft.ai/")

    size = _best_size(w, h)
    style = cfg.get("recraft_style", "realistic_image")
    if style not in {"realistic_image", "digital_illustration", "vector_illustration"}:
        log(f"[Recraft] 未知风格 {style!r}，回落 realistic_image")
        style = "realistic_image"
    model = cfg.get("recraft_model", "").strip() or RECRAFT_DEFAULT
    log(f"► Recraft {model}  尺寸={size}  风格={style}")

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
                json={
                    "prompt": prompt,
                    "style": style,
                    "n": 1,
                    "size": size,
                    "model": model,
                },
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
        return image_bytes, f"Recraft/{model}-{style}"

    b64 = data[0].get("b64_json", "")
    if b64:
        try:
            img = base64.b64decode(b64)
        except (ValueError, TypeError) as exc:
            raise ProviderInvalidResponseError(f"Recraft base64 解码失败: {exc}") from exc
        log(f"  ✓ Recraft {model} 成功（base64）{len(img) // 1024}KB")
        return img, f"Recraft/{model}-{style}"

    raise ProviderInvalidResponseError("Recraft 响应中无图片数据")
