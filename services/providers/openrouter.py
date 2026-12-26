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
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    raise_for_response,
    reset_billed,
)
from services.providers._net import wait_before_retry as _wait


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
# 默认模型取自 OpenRouter 公开模型表（2026-12-26 核对，GET /api/v1/models
# 过滤 output_modalities 含 image：Google Nano Banana 系 8 个 ID——含 2 个
# 2026-12-28 到期的 preview——加 openai/gpt-5.4-image-2，另有 :batch 变体
# 与 auto 路由）。最新旗舰是 google/gemini-nano-banana-3（2026-12-08 上架），
# 端点含 /api/v1/images。
# 表内没有 $0 价格的图像模型，保留 free 分类是延续现有归类，实际以账户
# 余量为准，失败时会被调度器跳过。
DEFAULT_MODEL = "google/gemini-nano-banana-3"
_DEFAULT_MODEL = DEFAULT_MODEL  # 兼容旧引用
# 不接受 seed 的模型：Google 官方模型卡注明 Nano Banana 3 设置 seed /
# temperature / topP / topK 会返回 HTTP 400；OpenRouter 的 Google 端点参数表
# 也不含 seed。命中时不下发该字段，可复现性让位于请求被受理。
_SEED_UNSUPPORTED = frozenset({"google/gemini-nano-banana-3"})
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
    if seed and seed > 0 and model not in _SEED_UNSUPPORTED:
        payload["seed"] = seed

    # ── 持锁范围仅限限速等待：预占时间槽后立即放锁 ──────────────────
    # 修复：原版锁覆盖整个重试循环，429 退避与 HTTP 超时都持锁，
    # 批量并发时其余线程最长被阻塞数分钟。等待/请求均在锁外执行。
    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        _LAST_DONE[0] = time.time()  # 预占时间槽，锁外等待/请求

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            log(f"[OpenRouter] 尝试 {attempt}/{_MAX_RETRIES}，模型：{model}…")
            # 请求一旦发出就可能计费：超时/解析失败不得内联重试
            mark_billed()
            resp = _get_session().post(
                _ENDPOINT,
                headers=headers,
                json=payload,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 429:
                log("[OpenRouter] 速率限制，等待 30s…")
                reset_billed()  # 请求被拒收，没有计费
                _wait(30, cfg)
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
        except requests.RequestException as e:
            # 请求可能已被服务端接收并计费：不再内联重试
            raise ProviderTransientError(f"OpenRouter 网络请求失败：{e}") from e

    raise ProviderTransientError("OpenRouter 全部尝试均触发速率限制（429）")


def _extract_image(data: dict) -> bytes:
    """统一 Image API 响应：data[].b64_json。"""
    items = data.get("data", [])
    if not items:
        raise ProviderInvalidResponseError(f"OpenRouter 响应无 data 字段：{data}")

    b64 = items[0].get("b64_json", "")
    if not b64:
        raise ProviderInvalidResponseError(f"OpenRouter 响应中未找到 b64_json：{items[0]}")
    return base64.b64decode(b64)
