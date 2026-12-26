"""
services/providers/ideogram.py — Ideogram 4.6（文字入图）
文字入图首选接口，可靠渲染 Banner、海报、标签、LOGO 中的文字。
API: POST https://api.ideogram.ai/v2/image/generate/ideogram-4-6
Key: Header  Api-Key: <key>
Body: multipart/form-data（官方 SDK 示例也接受同字段的 JSON）

2026-12-26 对照 Ideogram 官方 API 参考与模型页：
  · Ideogram 4.6 是官方最新模型（生成或编辑，最高 4K）；旧的
    v1/ideogram-v4/generate 已有 v2 替代端点，官方未公布移除日期
  · 4.6 用 quality（very_low / low / medium / high，默认 medium）取代
    v4 的 rendering_speed；size 支持 "auto" / "auto_2k" / "auto_4k" /
    "source" 或精确 "WIDTHxHEIGHT"
  · 精确尺寸约束：两边均为 32 的倍数且 ≥256，单边 ≤8192，总面积
    ≤4096x4096，宽高比 ≤6:1；计费按出图像素分档：≤1024² 记 1K、
    ≤2048² 记 2K（两档同价），再往上记 4K
"""

import threading
import time
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidRequestError,
    ProviderInvalidResponseError,
    ProviderPolicyError,
    ProviderRateLimitError,
    ProviderTransientError,
    classify_http_error,
)
from services.providers._net import (
    fit_area,
    get_session as _get_session,
    mark_billed,
    safe_error_text as _safe_error_text,
    safe_get_image as _safe_get_image,
)

PROVIDER_INFO = {
    "id": "ideogram",
    "name": "Ideogram 4.6 (文字入图)",
    "category": "commercial",
    "config_key": "ideogram_key",
}


_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0  # Ideogram 免费层建议间隔

_ENDPOINT = "https://api.ideogram.ai/v2/image/generate/ideogram-4-6"

# 官方 quality 枚举（由低到高）；默认 medium。配置向导的画质下拉从这里取值
IDEOGRAM_QUALITIES = ("very_low", "low", "medium", "high")
# 旧配置键 ideogram_rendering_speed（v4 时代的取值）→ 4.6 的 quality
_LEGACY_SPEED_TO_QUALITY = {"TURBO": "low", "DEFAULT": "medium", "QUALITY": "high"}

# 精确尺寸：面积封顶在 2048×2048（2K 计费档，与 1K 同价），宽高比夹到 6:1 以内
_AREA_SIDE = 2048
_SIZE_STEP = 32
_MIN_SIDE = 256
_MAX_RATIO = 6


def _size(w: int, h: int) -> str:
    """请求尺寸 → 4.6 的精确 "WIDTHxHEIGHT"。"""
    w, h = max(1, int(w)), max(1, int(h))
    if w / h > _MAX_RATIO:
        w = h * _MAX_RATIO
    elif h / w > _MAX_RATIO:
        h = w * _MAX_RATIO
    cw, ch = fit_area(w, h, _AREA_SIDE, _SIZE_STEP, _MIN_SIDE)
    short, long_ = min(cw, ch), max(cw, ch)
    if long_ > _MAX_RATIO * short:
        # 取整后可能略微超过 6:1：从长边退到 32 的倍数
        long_ = (_MAX_RATIO * short // _SIZE_STEP) * _SIZE_STEP
        cw, ch = (long_, short) if cw >= ch else (short, long_)
    return f"{cw}x{ch}"


def _quality(cfg: dict, log: Callable) -> str:
    quality = str(cfg.get("ideogram_quality", "") or "").strip().lower()
    if not quality:
        quality = _LEGACY_SPEED_TO_QUALITY.get(str(cfg.get("ideogram_rendering_speed", "")).upper(), "medium")
    if quality not in IDEOGRAM_QUALITIES:
        log(f"[Ideogram] 未知画质 {quality!r}，回落 medium")
        quality = "medium"
    return quality


def try_ideogram(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("ideogram_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Ideogram API Key！注册：https://ideogram.ai/")

    size = _size(w, h)
    quality = _quality(cfg, log)
    log(f"► Ideogram 4.6  尺寸={size}  画质={quality}")

    files = {
        "prompt": (None, prompt),
        "size": (None, size),
        "quality": (None, quality),
        "seed": (None, str(seed % 2_147_483_647)),
        "num_images": (None, "1"),
    }

    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        # 提交即可能计费：下载/解析失败不得重试整笔请求
        mark_billed()
        try:
            resp = _get_session().post(
                _ENDPOINT,
                headers={"Api-Key": key},
                files=files,
                timeout=120,
            )
        except requests.exceptions.ConnectionError as e:
            _LAST_DONE[0] = time.time()
            raise ProviderTransientError(f"无法连接 Ideogram: {e}")
        _LAST_DONE[0] = time.time()

    log(f"  状态: {resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("Ideogram API Key 无效")
    if resp.status_code == 429:
        raise ProviderRateLimitError("Ideogram 速率限制（HTTP 429），请稍后再试")
    if resp.status_code == 400:
        raise ProviderInvalidRequestError(f"Ideogram 请求错误: {_safe_error_text(resp)}")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"Ideogram 返回 {resp.status_code}: {_safe_error_text(resp)}")

    try:
        data = resp.json().get("data", [])
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderInvalidResponseError(f"Ideogram 响应解析失败: {exc}") from exc
    if not data or not isinstance(data[0], dict):
        raise ProviderInvalidResponseError("Ideogram 返回数据为空或格式异常")
    item = data[0]
    if not item.get("is_image_safe", True):
        raise ProviderPolicyError("Ideogram 安全过滤：该提示词未通过审核，无图片返回")
    img_url = item.get("url", "")
    if not img_url:
        raise ProviderInvalidResponseError("Ideogram 响应中无图片 URL")

    log("  下载图片中…")
    data = _safe_get_image(img_url, timeout=60)
    log(f"  ✓ Ideogram 4.6 成功  {len(data) // 1024}KB")
    return data, "Ideogram/4.6"
