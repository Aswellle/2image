"""
services/providers/gemini.py — Google Gemini 图像生成（文生图 + 图生图）

支持 Nano Banana 系列模型（可选值与默认见 config.model_catalog）：
  · gemini-nano-banana-3        → Nano Banana 3（最新旗舰，默认）
  · gemini-nano-banana-2.1      → Nano Banana 2.1
  · gemini-3.1-flash-image      → Nano Banana 2（上一代）
  · gemini-3.1-flash-lite-image → Nano Banana 2 Lite（轻量快速）
  · gemini-3-pro-image          → Nano Banana Pro（最强画质）

端点：POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
认证：Header x-goog-api-key
响应：candidates[0].content.parts[].inlineData.data（base64）

请求体不带采样参数：Nano Banana 3 对 temperature / topP / topK / seed 直接
返回 HTTP 400（官方模型卡）。思考等级也不传，沿用各模型默认值。
"""

import base64
import threading
import time
from typing import Callable, Tuple

import requests

from config.model_catalog import GEMINI_IMAGE_DEFAULT, GEMINI_IMAGE_MODELS
from services.generation.errors import (
    ProviderConfigError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderTransientError,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    nearest_aspect_ratio,
    reset_billed,
    normalize_reference_image,
    raise_for_response,
    wait_before_retry as _wait,
)


PROVIDER_INFO = {
    "id": "gemini",
    "name": "Gemini Nano Banana (按量计费)",
    "category": "free",
    "config_key": "gemini_key",
    "description": "Nano Banana 系列：3/2.1/2/2 Lite/Pro",
    "supports_img2img": True,
}
# ── 串行锁（防批量变体并发触发速率限制）──────────────────────────────
_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTV = 2.0  # 官方图像接口按量计费，串行限速以免批量并发被 429 拒收

_DEFAULT_MODEL = GEMINI_IMAGE_DEFAULT  # 默认图像模型（可选值见 config.model_catalog）
_ENDPOINT_TPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# 带思考的生成比上一代慢，2K 档还要再放大：留足余量，超时意味着已计费却拿不到图
_TIMEOUT = 120
_MAX_RETRIES = 3


# 文生图宽高比：官方 generationConfig.imageConfig.aspectRatio 的通用取值
_ASPECTS = ("1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16")
# 长边达到这一像素就按 2K 档输出（界面尺寸预设里只有 1920x1080 会命中）
_2K_LONG_SIDE = 1900


def image_config_for(w: int, h: int, ref_image) -> dict:
    """文生图按所选尺寸传宽高比与分辨率档（付费档的 Nano Banana Pro 入口共用）。

    此前请求体不带任何尺寸信息，用户选的 16:9 / 9:16 被静默忽略、出图
    恒为方图。方图与图生图（沿用参考图比例）不传比例，保持与原请求一致。

    分辨率档（imageConfig.imageSize）省略时模型输出 1K，16:9 只有
    1376x768（官方分辨率表）——选 1920x1080 也一样。长边 ≥ 1900 时改请求
    2K 档。不请求 4K/8K：响应体积与耗时很容易越过取图上限和超时，费用还高出一个量级。
    """
    if ref_image is not None:
        return {}
    config: dict = {}
    aspect = nearest_aspect_ratio(w, h, _ASPECTS)
    if aspect != "1:1":
        config["aspectRatio"] = aspect
    if max(w, h) >= _2K_LONG_SIDE:
        config["imageSize"] = "2K"
    return config


def shrink_image_config(payload: dict) -> bool:
    """HTTP 400 时收缩 imageConfig，返回是否还有可重发的形态（两条入口共用）。

    先只撤分辨率档位（个别旧模型不认 imageSize），保留宽高比；仍被拒才
    连宽高比一起撤掉。两种 400 都发生在请求被受理之前，不涉及计费。
    """
    generation_config = payload["generationConfig"]
    image_config = generation_config.get("imageConfig")
    if not image_config:
        return False
    if image_config.get("imageSize"):
        image_config.pop("imageSize")
        if image_config:
            return True  # 宽高比保留，只降回默认的 1K 档
    elif "aspectRatio" in image_config:
        image_config.pop("aspectRatio")
    else:
        return False
    generation_config.pop("imageConfig")
    return True


def try_gemini(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("gemini_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Google Gemini API Key！注册：https://aistudio.google.com/")

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
    }

    # 可通过 cfg["gemini_model"] 切换图像模型（默认与可选值见
    # config.model_catalog）；下拉为只读，目录外值只会来自旧版本配置，
    # 归一化到默认
    model = cfg.get("gemini_model", "").strip()
    if model not in GEMINI_IMAGE_MODELS:
        if model:
            log(f"[Gemini] 模型 {model!r} 不在目录，已归一化到默认 {GEMINI_IMAGE_DEFAULT}")
        model = GEMINI_IMAGE_DEFAULT
    endpoint = _ENDPOINT_TPL.format(model=model)

    ref_image = cfg.get("_ref_image")  # bytes or None（图生图参考图）
    parts = [{"text": prompt}]
    if ref_image is not None:
        try:
            ref_bytes, mime = normalize_reference_image(ref_image)
        except ValueError as exc:
            raise ProviderConfigError(f"Gemini 图生图参考图格式不支持：{exc}") from exc
        parts.append(
            {
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(ref_bytes).decode("ascii"),
                }
            }
        )
        log(f"[Gemini] 图生图模式，参考图 {len(ref_bytes) // 1024}KB")

    # Gemini generateContent 图像生成请求体
    # 注意：responseModalities 必须同时包含 TEXT 和 IMAGE，
    # 只传 IMAGE 会被官方 API 拒绝（哪怕文本部分被忽略不用）。
    generation_config = {"responseModalities": ["TEXT", "IMAGE"]}
    image_config = image_config_for(w, h, ref_image)
    if image_config:
        generation_config["imageConfig"] = image_config
    payload = {"contents": [{"parts": parts}], "generationConfig": generation_config}

    # ── 持锁范围仅限限速等待：预占时间槽后立即放锁 ──────────────────
    # 修复：原版锁覆盖整个重试循环，429 等待与 HTTP 超时都持锁，
    # 批量并发时其余线程最长被阻塞数分钟。等待/请求均在锁外执行。
    with _LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTV:
            time.sleep(_MIN_INTV - gap)
        _LAST_DONE[0] = time.time()

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            log(f"[Gemini] 尝试 {attempt}/{_MAX_RETRIES}…")
            # 请求一旦发出就可能计费：超时/解析失败不得内联重试
            mark_billed()
            resp = _get_session().post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 429:
                log("[Gemini] 触发速率限制，等待 30s…")
                reset_billed()  # 请求被拒收，没有计费
                _wait(30, cfg)
                continue
            if resp.status_code == 400 and shrink_image_config(payload):
                # 模型不接受分辨率档位或宽高比配置：请求未被受理（未计费），
                # 收缩图像配置后重发
                log("[Gemini] 模型未接受图像配置，收缩后重试…")
                continue
            if resp.status_code != 200:
                raise_for_response(resp, PROVIDER_INFO["name"])

            try:
                data = resp.json()
                # 解析 base64 图片数据
                image_bytes = _extract_image(data, log)
            except ProviderError:
                raise
            except (ValueError, TypeError, AttributeError) as exc:
                raise ProviderInvalidResponseError(f"Gemini 响应解析失败：{exc}") from exc
            log("[Gemini] 生成成功 ✓")
            return (image_bytes, f"Gemini/{model}")

        except ProviderError:
            raise  # 类型化错误直通：重试/回退由 orchestrator 按 code 决策
        except requests.RequestException as e:
            # 请求可能已被服务端接收并计费：不再内联重试
            raise ProviderTransientError(f"Gemini 网络请求失败：{e}") from e

    raise ProviderTransientError("Gemini 全部尝试均触发速率限制（429）")


def _extract_image(data: dict, log: Callable) -> bytes:
    """从 Gemini 响应中提取 base64 图片数据并解码。"""
    candidates = data.get("candidates", [])
    if not candidates:
        raise ProviderInvalidResponseError("Gemini 响应无 candidates（格式异常）")

    parts = candidates[0].get("content", {}).get("parts", [])
    for part in parts:
        inline = part.get("inlineData", {})
        b64 = inline.get("data", "")
        if b64:
            try:
                return base64.b64decode(b64)
            except Exception as e:
                raise ProviderInvalidResponseError(f"base64 解码失败：{e}")

    raise ProviderInvalidResponseError("Gemini 响应中未找到图片数据")
