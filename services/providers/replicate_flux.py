"""services/providers/replicate_flux.py — Replicate FLUX（文生图）

2026-12-26 对照 replicate.com 官方模型页内嵌 Input schema 校准：
  · flux-3.1-image（默认）：width/height 精确到像素（177–16384，
    0.25–16.8MP），没有 seed；mode 默认 quality
  · flux-3-image：只有 aspect_ratio（auto + 15 档）与 resolution 档位
    （768sq / 1k / 1.5k / 2k / 4k），没有宽高与 seed
  · flux-2-pro：aspect_ratio=custom 时才使用 width/height（256–2048、
    16 的倍数）；无 num_outputs 字段；input_images 支持最多 8 张参考图
    （本 provider 暂只做文生图）
  · flux-1.1-pro：width/height 同样仅 aspect_ratio=custom 生效
    （256–1440、32 的倍数）；无 num_outputs
  · flux-dev：只有 aspect_ratio 预设与 megapixels 档位，没有宽高；
    引导强度的字段名是 guidance
  · flux-pro（FLUX.1 [pro] 1.0）已移除：BFL 官方 2025-10 弃用了 FLUX Pro 1.0
    端点，存量配置值归一化到默认

此前对所有模型统一发 width/height/num_outputs——width/height 因
aspect_ratio 未设 custom 被忽略（出图恒 1:1），num_outputs 字段
根本不存在于 1.1-pro / 2-pro 的 schema。
"""

import base64

import requests

from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderQuotaError,
    ProviderTransientError,
    classify_http_error,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    nearest_aspect_ratio,
    wait_before_retry as _wait,
)
from services.providers._net import (
    safe_error_text as _safe_error_text,
)
from services.providers._net import (
    safe_get_image as _safe_get_image,
)

PROVIDER_INFO = {
    "id": "replicate_flux",
    "name": "💎 Replicate FLUX",
    "category": "paid",
    "config_key": "replicate_key",
    "try_fn": "try_replicate",
}


_MODELS = {
    "flux-3.1-image": "black-forest-labs/flux-3.1-image",
    "flux-3-image": "black-forest-labs/flux-3-image",
    "flux-2-pro": "black-forest-labs/flux-2-pro",
    "flux-1.1-pro": "black-forest-labs/flux-1.1-pro",
    "flux-dev": "black-forest-labs/flux-dev",
}

# 下拉可见顺序（官方在册的 FLUX 3.1 Image 为默认，1.x 为 legacy）
MODEL_ORDER = ["flux-3.1-image", "flux-3-image", "flux-2-pro", "flux-1.1-pro", "flux-dev"]
MODEL_DEFAULT = "flux-3.1-image"

# 下拉可读名称（zh-CN 单语策略，见 model_catalog 治理边界）
REPLICATE_IMAGE_NAMES: dict[str, str] = {
    "flux-3.1-image": "Replicate FLUX 3.1 Image (推荐)",
    "flux-3-image": "Replicate FLUX 3 Image",
    "flux-2-pro": "Replicate FLUX.2 Pro",
    "flux-1.1-pro": "Replicate FLUX 1.1 Pro (旧版)",
    "flux-dev": "Replicate FLUX 1 Dev (旧版)",
}

_FLUX31_DIMS = (256, 2048, 16)  # min, max, multiple；官方下限 177、上限 16384
_FLUX2_DIMS = (256, 2048, 16)
_FLUX1_PRO_DIMS = (256, 1440, 32)
# 官方 schema 的 aspect_ratio 预设
_FLUX3_ASPECTS = (
    "21:9",
    "2:1",
    "16:9",
    "3:2",
    "7:5",
    "4:3",
    "5:4",
    "1:1",
    "4:5",
    "3:4",
    "5:7",
    "2:3",
    "9:16",
    "1:2",
    "9:21",
)
_FLUX_DEV_ASPECTS = ("1:1", "16:9", "21:9", "3:2", "2:3", "4:5", "5:4", "3:4", "4:3", "9:16", "9:21")


def _clamp(w: int, h: int, lo: int, hi: int, mult: int) -> tuple[int, int]:
    cw = max(lo, min(hi, round(w / mult) * mult))
    ch = max(lo, min(hi, round(h / mult) * mult))
    return cw, ch


def _flux3_resolution(w: int, h: int) -> str:
    """按请求的长边挑 FLUX 3 的分辨率档：界面最大 1920 落在 1.5k。"""
    long_side = max(w, h)
    if long_side >= 2800:
        return "2k"
    if long_side >= 1600:
        return "1.5k"
    return "1k"


def _build_input(slug: str, prompt: str, w: int, h: int, seed: int) -> dict:
    """按各模型官方 schema 构造 input。"""
    seed = seed % 2147483647
    if slug == "flux-3.1-image":
        cw, ch = _clamp(w, h, *_FLUX31_DIMS)
        return {"prompt": prompt, "width": cw, "height": ch, "output_format": "png"}
    if slug == "flux-3-image":
        return {
            "prompt": prompt,
            "aspect_ratio": nearest_aspect_ratio(w, h, _FLUX3_ASPECTS),
            "resolution": _flux3_resolution(w, h),
            "output_format": "png",
        }
    if slug == "flux-2-pro":
        cw, ch = _clamp(w, h, *_FLUX2_DIMS)
        return {
            "prompt": prompt,
            "aspect_ratio": "custom",
            "width": cw,
            "height": ch,
            "output_format": "png",
            "seed": seed,
        }
    if slug == "flux-1.1-pro":
        cw, ch = _clamp(w, h, *_FLUX1_PRO_DIMS)
        return {
            "prompt": prompt,
            "aspect_ratio": "custom",
            "width": cw,
            "height": ch,
            "output_format": "png",
            "seed": seed,
        }
    # flux-dev：官方 schema 只有 aspect_ratio 预设与 megapixels 档位，没有宽高
    return {
        "prompt": prompt,
        "aspect_ratio": nearest_aspect_ratio(w, h, _FLUX_DEV_ASPECTS),
        "megapixels": "1",
        "num_inference_steps": 28,
        "guidance": 3.5,
        "seed": seed,
        "output_format": "png",
    }


def _size_tag(body_input: dict) -> str:
    """日志里的尺寸：精确像素的模型显示宽高，档位模型显示比例与档位。"""
    if "width" in body_input:
        return f"{body_input['width']}×{body_input['height']}"
    tier = body_input.get("resolution") or f"{body_input.get('megapixels', '')}MP"
    return f"{body_input['aspect_ratio']} {tier}".strip()


def try_replicate(prompt, w, h, seed, cfg, log):
    key = cfg.get("replicate_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 Replicate API Token，请在「💎 付费接口配置」中填写")
    slug = cfg.get("replicate_model", MODEL_DEFAULT)
    if slug not in _MODELS:
        # 下拉为只读，目录外值（含旧下拉无效项与已移除的 flux-pro）归一化到默认
        if slug:
            log(f"[Replicate] 模型 {slug!r} 不在注册表，已归一化到默认 {MODEL_DEFAULT}")
        slug = MODEL_DEFAULT
    path = _MODELS[slug]
    body_input = _build_input(slug, prompt, w, h, seed)
    log(f"► Replicate  模型={path}  {_size_tag(body_input)}")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "wait"}
    # 创建 prediction 即可能计费：轮询/下载失败不得重试整笔请求
    mark_billed()
    resp = _get_session().post(
        f"https://api.replicate.com/v1/models/{path}/predictions",
        headers=headers,
        json={"input": body_input},
        timeout=90,
    )
    log(f"  状态: {resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("Replicate Token 无效")
    if resp.status_code == 402:
        raise ProviderQuotaError("Replicate 余额不足")
    if resp.status_code not in (200, 201):
        raise classify_http_error(resp.status_code, f"Replicate 返回 {resp.status_code}: {_safe_error_text(resp)}")
    try:
        j = resp.json()
    except (ValueError, TypeError) as exc:
        raise ProviderInvalidResponseError(f"Replicate 提交响应解析失败: {exc}") from exc
    if not isinstance(j, dict):
        raise ProviderInvalidResponseError(f"Replicate 提交响应格式异常: {type(j).__name__}")
    pred_id = j.get("id")
    status = j.get("status", "")
    output = j.get("output")
    if status != "succeeded" and pred_id:
        log(f"  轮询中（id={pred_id[:8]}）…")
        for i in range(40):
            _wait(3, cfg)
            # prediction 已创建并计费：轮询抖动时继续等待，而不是放弃结果
            try:
                pr = _get_session().get(
                    f"https://api.replicate.com/v1/predictions/{pred_id}",
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=20,
                )
                pr.raise_for_status()
                pj = pr.json()
            except requests.HTTPError as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                if code is not None and code != 429 and 400 <= code < 500:
                    # 任务不存在/无权访问：继续轮询只会空转到超时
                    raise ProviderInvalidResponseError(f"Replicate 轮询失败：HTTP {code}") from exc
                log(f"  [{i + 1}/40] 轮询异常，继续等待: {exc}")
                continue
            except (requests.RequestException, ValueError) as exc:
                log(f"  [{i + 1}/40] 轮询异常，继续等待: {exc}")
                continue
            if not isinstance(pj, dict):
                log(f"  [{i + 1}/40] 轮询响应格式异常，继续等待")
                continue
            status = pj.get("status", "")
            log(f"  [{i + 1}/40] status={status}")
            if status == "succeeded":
                output = pj.get("output")
                break
            if status in ("failed", "canceled"):
                raise ProviderInvalidResponseError(f"Replicate 任务失败: {pj.get('error', '')}")
        else:
            raise ProviderTransientError("Replicate 120s 超时")
    if isinstance(output, list) and output:
        img_url = output[0]
    elif isinstance(output, str):
        img_url = output
    else:
        raise ProviderInvalidResponseError(f"Replicate 输出格式未知: {output}")
    if not isinstance(img_url, str) or not img_url:
        raise ProviderInvalidResponseError(f"Replicate 输出中无有效图片地址: {output}")
    if img_url.startswith("data:"):
        if "," not in img_url:
            raise ProviderInvalidResponseError(f"Replicate 返回畸形 data URI: {img_url[:60]}")
        log(f"  ✓ Replicate {slug} 成功（data URI）")
        try:
            return base64.b64decode(img_url.split(",", 1)[1]), f"Replicate/{slug}"
        except Exception as e:
            raise ProviderInvalidResponseError(f"Replicate data URI base64 解码失败: {e}")
    log(f"  下载图片: {img_url[:60]}…")
    data = _safe_get_image(img_url, timeout=60)
    log(f"  ✓ Replicate {slug} 成功")
    return data, f"Replicate/{slug}"
