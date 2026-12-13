"""
services/providers/together_ai.py
Together AI — FLUX.1-schnell
端点: POST https://api.together.xyz/v1/images/generations
认证: Bearer Token
响应: {data:[{url: "..."} | {b64_json: "..."}]}

计费口径（2026-12 复核）：
  · 官方弃用页（docs.together.ai/docs/deprecations）列明
    black-forest-labs/FLUX.1-schnell-Free 已于 2025-12-23 从 Serverless
    API 下线——带 "-Free" 后缀的模型 id 会直接失败。
  · 现调用不带后缀的 black-forest-labs/FLUX.1-schnell，按量计费；
    新账户可能附带赠送额度，以官网账单页为准。
  · 因此本接口按「可能超额计费的免费档」处理：请求发出前 mark_billed()，
    不内联重试；在 budget.OVERAGE_PROVIDERS 中登记，用户开启
    free_overage_daily_budget_usd 后受独立预算桶约束。
"""

import threading
import time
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
    fit_size,
    get_session as _get_session,
    mark_billed,
    reset_billed,
    safe_get_image as _safe_get_image,
    raise_for_response,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "together_ai",
    "name": "Together AI FLUX.1-schnell (按量计费)",
    "category": "free",
    "config_key": "together_key",
}


# ── 串行锁（防批量变体并发触发速率限制）──────────────────────────────
_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0  # Together AI 建议最小请求间隔（秒）

_ENDPOINT = "https://api.together.xyz/v1/images/generations"
_MODEL = "black-forest-labs/FLUX.1-schnell"
_TIMEOUT = 120
_MAX_RETRIES = 3


def try_together_ai(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("together_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Together AI API Key！注册：https://api.together.ai/")

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    cw, ch = _fit(w, h)
    payload = {
        "model": _MODEL,
        "prompt": prompt,
        "n": 1,
        "width": cw,
        "height": ch,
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

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            log(f"[Together AI] 尝试 {attempt}/{_MAX_RETRIES}…")
            # 请求一旦发出就可能计费：超时/解析失败不得内联重试
            mark_billed()
            resp = _get_session().post(
                _ENDPOINT,
                headers=headers,
                json=payload,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 429:
                log("[Together AI] 触发速率限制，等待 30s…")
                reset_billed()  # 请求被拒收，没有计费
                _wait(30, cfg)
                continue
            if resp.status_code == 402:
                raise ProviderQuotaError("Together AI 余额不足，请前往 https://api.together.ai/ 充值。")
            if resp.status_code == 404:
                # 404 是「该接口的免费模型下线」这类供应商侧问题，不是
                # 调用方参数错误；用 fallback=False 的 InvalidRequest 会
                # 直接终止整条自动路由链，必须改为可回退的错误。
                raise ProviderInvalidResponseError(
                    "Together AI 模型不可用（FLUX.1-schnell 可能已调整或下线），"
                    "请前往 https://api.together.ai/ 确认当前可用模型。"
                )
            if resp.status_code != 200:
                raise_for_response(resp, "Together AI FLUX.1-schnell (按量计费)")

            try:
                data = resp.json()
                image_bytes = _extract_image(data, log)
            except ProviderError:
                raise
            except (ValueError, TypeError, AttributeError) as exc:
                raise ProviderInvalidResponseError(f"Together AI 响应解析失败：{exc}") from exc
            log("[Together AI] 生成成功 ✓")
            return (image_bytes, "TogetherAI/FLUX.1-schnell")

        except ProviderError:
            raise  # 类型化错误直通：重试/回退由 orchestrator 按 code 决策
        except requests.RequestException as e:
            # 请求可能已被服务端接收并计费：不再内联重试
            raise ProviderTransientError(f"Together AI 网络请求失败：{e}") from e

    raise ProviderTransientError("Together AI 全部尝试均触发速率限制（429）")


def _extract_image(data: dict, log: Callable) -> bytes:
    """解析 {data:[{url}]} 格式并下载图片。"""
    items = data.get("data", [])
    if not items:
        raise ProviderInvalidResponseError(f"Together AI 响应无 data 字段：{data}")

    url = items[0].get("url", "")
    if not url:
        import base64

        b64 = items[0].get("b64_json", "")
        if b64:
            return base64.b64decode(b64)
        raise ProviderInvalidResponseError(f"Together AI 响应无 url 或 b64_json：{items[0]}")

    log(f"[Together AI] 下载图片：{url[:80]}…")
    return _safe_get_image(url, timeout=60)


def _fit(w: int, h: int) -> tuple[int, int]:
    """对齐到 64 的倍数并限制在 [256, 1440]，同时保持请求的宽高比。"""
    # 分别钳制两边会把 1920×1080 压成 1440×1088，比例明显失真
    return fit_size(w, h, 1440, 64, 256)
