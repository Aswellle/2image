"""
services/providers/openrouter.py
OpenRouter 统一 Image API
端点: POST https://openrouter.ai/api/v1/images
认证: Bearer Token
响应: data[].b64_json

FIX 2026-07: OpenRouter 已上线专门的统一 Image API（/api/v1/images），
官方博客称之后"新图像模型只会加到这个专用 Image API"，旧的
/api/v1/chat/completions + modalities:["image"] 路由是否还继续可用
未被确认，故直接切到新端点。另外：截至目前没有在官方文档/博客里找到
任何 $0 价格的免费图像模型（旧默认的 "FLUX.1-schnell:free" 这类
":free" 图像模型后缀未再出现），免费可用性存疑——保留 free 分类是
延续现有归类，实际以账户余量为准，失败时会被调度器跳过。
"""

import threading
import time
import base64
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderConfigError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderQuotaError,
    ProviderTransientError,
)
from services.providers._net import get_session as _get_session, raise_for_response


PROVIDER_INFO = {
    "id": "openrouter",
    "name": "OpenRouter (统一 Image API)",
    "category": "free",
    "config_key": "openrouter_key",
}


# ── 串行锁 ────────────────────────────────────────────────────────────
_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 3.0

_ENDPOINT = "https://openrouter.ai/api/v1/images"
# 默认模型取自 openrouter.ai 公开模型表实测（2026-11，GET /api/v1/models
# 过滤 output_modalities 含 image 的 13 个在册模型）——图像阵容即
# Gemini 系 + GPT-Image 系；旧默认 bytedance-seed/seedream-4.5 不在
# 在册列表（请求会报模型不存在），且当前无 $0 价格的免费图像模型，
# 保留 free 分类是延续现有归类，实际以账户余量为准，失败时会被
# 调度器跳过。
DEFAULT_MODEL = "google/gemini-3.1-flash-image"
_DEFAULT_MODEL = DEFAULT_MODEL  # 兼容旧引用
_TIMEOUT = 120
_MAX_RETRIES = 3


def try_openrouter(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("openrouter_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 OpenRouter API Key！注册：https://openrouter.ai/keys")

    model = cfg.get("openrouter_model", "").strip() or _DEFAULT_MODEL

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "size": f"{w}x{h}",
    }
    if seed and seed > 0:
        payload["seed"] = seed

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
            log(f"[OpenRouter] 尝试 {attempt}/{_MAX_RETRIES}，模型：{model}…")
            resp = _get_session().post(
                _ENDPOINT,
                headers=headers,
                json=payload,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 429:
                log("[OpenRouter] 速率限制，等待 30s…")
                time.sleep(30)
                continue
            if resp.status_code == 402:
                raise ProviderQuotaError("OpenRouter 余额不足，请充值或更换其他模型。")
            if resp.status_code != 200:
                raise_for_response(resp, "OpenRouter (统一 Image API)")

            try:
                data = resp.json()
                image_bytes = _extract_image(data)
            except ProviderError:
                raise
            except (ValueError, TypeError, AttributeError) as exc:
                raise ProviderInvalidResponseError(f"OpenRouter 响应解析失败：{exc}") from exc
            log(f"[OpenRouter] 生成成功 ✓ 模型：{model}")
            return (image_bytes, f"OpenRouter/{model.split('/')[-1]}")

        except ProviderError:
            raise  # 类型化错误直通：重试/回退由 orchestrator 按 code 决策
        except (ValueError, RuntimeError) as e:
            last_err = e
            log(f"[OpenRouter] 错误：{e}")
            if attempt < _MAX_RETRIES:
                time.sleep(4 * attempt)
        except requests.RequestException as e:
            last_err = RuntimeError(str(e))
            log(f"[OpenRouter] 网络错误：{e}")
            if attempt < _MAX_RETRIES:
                time.sleep(4 * attempt)

    if last_err is None:  # 全部尝试都被内联 429 消耗时没有任何错误记录
        last_err = RuntimeError("全部尝试均触发速率限制（429）")
    raise ProviderTransientError(f"OpenRouter 全部重试失败：{last_err}")


def _extract_image(data: dict) -> bytes:
    """统一 Image API 响应：data[].b64_json。"""
    items = data.get("data", [])
    if not items:
        raise ProviderInvalidResponseError(f"OpenRouter 响应无 data 字段：{data}")

    b64 = items[0].get("b64_json", "")
    if not b64:
        raise ProviderInvalidResponseError(f"OpenRouter 响应中未找到 b64_json：{items[0]}")
    return base64.b64decode(b64)
