"""
services/providers/gemini_nano_banana_pro.py
Google Gemini 3 Pro Image ("Nano Banana Pro") — 旗舰级图像模型
端点: POST https://generativelanguage.googleapis.com/v1beta/models/gemini-3-pro-image:generateContent
认证: Header x-goog-api-key（与 gemini.py 共用同一个 Google AI Studio Key）
响应: candidates[0].content.parts[].inlineData.data  (base64)

Nano Banana Pro 有两条入口，调用的是同一个模型、发出去的请求完全一致，
只有预算口径不同（本模块是付费档的那一条）：
  · 本入口：模型固定为 Pro，按付费档归类并计入付费日预算，自动模式需
    开启「允许调用付费接口」
  · gemini.py（Nano Banana 3 / 2.1 / 2 / Lite，下拉里也可选 Pro）：免费档，
    计入免费档超额预算（默认不启用），自动模式默认参与
官方图像模型均无免费层；Pro 的 1K 与 2K 同价，两条入口都按 gemini.py 的
规则请求分辨率档（长边 ≥ 1900 走 2K）。
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import GEMINI_NB_PRO
from services.generation.errors import (
    ProviderConfigError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderRateLimitError,
    ProviderTransientError,
)
from services.providers._net import get_session as _get_session
from services.providers._net import mark_billed
from services.providers._net import normalize_reference_image
from services.providers._net import raise_for_response
from services.providers._net import reset_billed
from services.providers._net import wait_before_retry as _wait
from services.providers.gemini import image_config_for
from services.providers.gemini import shrink_image_config

PROVIDER_INFO = {
    "id": "gemini_nano_banana_pro",
    "name": "💎 Nano Banana Pro",
    "category": "paid",
    "config_key": "gemini_key",
    "supports_img2img": True,
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0

_MODEL = GEMINI_NB_PRO  # 与目录值锁定（tests/test_model_catalog_consistency.py）
_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{_MODEL}:generateContent"
_TIMEOUT = 120
_MAX_RETRIES = 3


def try_gemini_nano_banana_pro(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("gemini_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Google Gemini API Key！注册：https://aistudio.google.com/")

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
    }

    ref_image = cfg.get("_ref_image")  # bytes or None（图生图参考图）
    parts = [{"text": prompt}]
    if ref_image is not None:
        try:
            ref_bytes, mime = normalize_reference_image(ref_image)
        except ValueError as exc:
            raise ProviderConfigError(f"Nano Banana Pro 图生图参考图格式不支持：{exc}") from exc
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(ref_bytes).decode("ascii"),
                }
            }
        )
        log(f"[Nano Banana Pro] 图生图模式，参考图 {len(ref_bytes) // 1024}KB")

    # responseModalities 必须同时包含 TEXT 和 IMAGE，纯 IMAGE 会被拒绝
    generation_config = {"responseModalities": ["TEXT", "IMAGE"]}
    image_config = image_config_for(w, h, ref_image)
    if image_config:
        generation_config["imageConfig"] = image_config
    payload = {"contents": [{"parts": parts}], "generationConfig": generation_config}

    # ── 持锁范围仅限限速等待：预占时间槽后立即放锁 ──────────────────
    # 修复：原版锁覆盖整个重试循环，429 退避与 HTTP 超时都持锁，
    # 批量并发时其余线程最长被阻塞数分钟。等待/请求均在锁外执行。
    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        _LAST_DONE[0] = time.time()  # 预占时间槽，锁外等待/请求

    last_err = None
    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            log(f"[Nano Banana Pro] 尝试 {attempt}/{_MAX_RETRIES}…")
            # 请求一旦发出就可能计费：超时/解析失败不得内联重试
            mark_billed()
            resp = _get_session().post(
                _ENDPOINT,
                headers=headers,
                json=payload,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 429:
                log("[Nano Banana Pro] 触发速率限制，等待 30s…")
                reset_billed()  # 请求被拒收，没有计费
                _wait(30, cfg)
                continue
            if resp.status_code == 400 and shrink_image_config(payload):
                # 模型不接受分辨率档位或宽高比配置：请求未被受理（未计费），
                # 收缩图像配置后重发
                log("[Nano Banana Pro] 模型未接受图像配置，收缩后重试…")
                continue
            if resp.status_code != 200:
                raise_for_response(resp, "💎 Nano Banana Pro")

            try:
                data = resp.json()
                image_bytes = _extract_image(data)
            except ProviderError:
                raise
            except (ValueError, TypeError, AttributeError) as exc:
                raise ProviderInvalidResponseError(f"Nano Banana Pro 响应解析失败：{exc}") from exc
            log("[Nano Banana Pro] 生成成功 ✓")
            return (image_bytes, "Gemini/Nano-Banana-Pro")

        except ProviderError:
            raise  # 类型化错误直通：重试/回退由 orchestrator 按 code 决策
        except requests.RequestException as e:
            # 请求可能已被服务端接收并计费：不再内联重试
            raise ProviderTransientError(f"Nano Banana Pro 网络请求失败：{e}") from e
        except (ValueError, RuntimeError) as e:
            last_err = e
            log(f"[Nano Banana Pro] 错误：{e}")
            if attempt < _MAX_RETRIES:
                _wait(3 * attempt, cfg)

    if last_err is None:  # 每次提交都被 429 拒收：请求没有受理，也没有计费
        raise ProviderRateLimitError("Nano Banana Pro 速率限制（HTTP 429），等待后重试仍被限速")
    raise ProviderTransientError(f"Nano Banana Pro 全部重试失败：{last_err}")


def _extract_image(data: dict) -> bytes:
    """从 Gemini 响应中提取 base64 图片数据并解码。"""
    candidates = data.get("candidates", [])
    if not candidates:
        raise ProviderInvalidResponseError("Nano Banana Pro 响应无 candidates（格式异常）")

    parts = candidates[0].get("content", {}).get("parts", [])
    for part in parts:
        inline = part.get("inlineData", {})
        b64 = inline.get("data", "")
        if b64:
            try:
                return base64.b64decode(b64)
            except Exception as e:
                raise ProviderInvalidResponseError(f"base64 解码失败：{e}")

    raise ProviderInvalidResponseError("Nano Banana Pro 响应中未找到图片数据")
