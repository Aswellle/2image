"""
services/providers/openai_image.py — OpenAI GPT-Image（文生图 + 图生图）

支持模型族（可选值与默认见 config.model_catalog，2026-12-26 官方在册）：
- gpt-image-2.6-flare / 2.6-sunburst：快速迭代 / 细节精修（2026-11-04 发布）
- gpt-image-2.5-flare / 2.5-sunburst：日常快速 / 能力最强
- 全家族支持任意 WIDTHxHEIGHT（16 的倍数，长边 ≤3840，宽高比 1:3–3:1）
- 全家族画质可选 low / medium / high / xhigh / max / auto
- 已关停/弃用的 gpt-image-1 系与 gpt-image-2（2027-02-10 关停）不在目录内，
  存量配置值在入口归一化到默认，请求不会带出旧 ID

与 DALL-E 3 请求/响应的关键差异：
  · 不再有 response_format 参数——GPT-Image 系列固定返回 b64_json
  · quality 取值变为 low/medium/high/auto（原 standard/hd 已不适用）
  · 新增 /v1/images/edits 端点：传入参考图即可做图生图/局部编辑
"""

import base64

from config.model_catalog import GPT_IMAGE_DEFAULT, GPT_IMAGE_MODELS, GPT_IMAGE_NAMES
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidRequestError,
    ProviderInvalidResponseError,
    ProviderPolicyError,
    ProviderQuotaError,
    ProviderRateLimitError,
    classify_http_error,
)
from services.providers._net import (
    get_session as _get_session,
    mark_billed,
    normalize_reference_image,
    safe_error_text as _safe_error_text,
)

PROVIDER_INFO = {
    "id": "openai_image",
    "name": "OpenAI GPT-Image (付费)",
    "category": "paid",
    "config_key": "openai_key",
    "description": "GPT-Image 系列：2.5 / 2.6（flare·sunburst）",
    "supports_img2img": True,
}

# 任意尺寸约束（官方）：两边均为 16 的倍数；长边 ≤3840；
# 宽高比 1:3–3:1；总像素 0.65MP–8.3MP。
_GPT2_MULT = 16
_GPT2_LONG_MAX = 3840
_GPT2_MIN_PX = 655_360
_GPT2_MAX_PX = 8_294_400


def _gpt2_size(w: int, h: int) -> str:
    """把请求的 w×h 映射为 GPT-Image（自 gpt-image-2 起）接受的 WIDTHxHEIGHT。

    约束：
      - 两边均为 16 的倍数
      - 长边 ≤3840
      - 宽高比 1:3–3:1
      - 总像素 0.65MP–8.3MP

    小尺寸必须整体等比放大，不能交替放大短边：后者会把 1024×576
    这类常见宽屏请求收敛成 816×816 方图，用户选的比例被静默丢弃。
    """
    w = max(1, int(w))
    h = max(1, int(h))

    def up16(v):
        return max(_GPT2_MULT, ((int(v) + _GPT2_MULT - 1) // _GPT2_MULT) * _GPT2_MULT)

    def down16(v):
        return max(_GPT2_MULT, (int(v) // _GPT2_MULT) * _GPT2_MULT)

    # 先约束宽高比 1:3–3:1
    if w / h > 3:
        w = h * 3
    elif h / w > 3:
        h = w * 3

    # 按统一缩放因子进入合法像素区间，保持原始宽高比
    px = w * h
    if px < _GPT2_MIN_PX:
        scale = (_GPT2_MIN_PX / px) ** 0.5
        w, h = up16(w * scale), up16(h * scale)
    elif px > _GPT2_MAX_PX:
        scale = (_GPT2_MAX_PX / px) ** 0.5
        w, h = down16(w * scale), down16(h * scale)
    else:
        w, h = up16(w), up16(h)

    # 长边上限
    if max(w, h) > _GPT2_LONG_MAX:
        scale = _GPT2_LONG_MAX / max(w, h)
        w, h = down16(w * scale), down16(h * scale)

    # 取整可能把像素数/宽高比推出边界：迭代修正，直到三项约束同时满足
    for _ in range(8):
        changed = False
        if w / h > 3:
            w = max(_GPT2_MULT, down16(h * 3))
            changed = True
        elif h / w > 3:
            h = max(_GPT2_MULT, down16(w * 3))
            changed = True
        px = w * h
        if px < _GPT2_MIN_PX:
            scale = (_GPT2_MIN_PX / px) ** 0.5 * 1.01
            w, h = up16(w * scale), up16(h * scale)
            changed = True
        elif px > _GPT2_MAX_PX:
            scale = (_GPT2_MAX_PX / px) ** 0.5 * 0.99
            w, h = down16(w * scale), down16(h * scale)
            changed = True
        if max(w, h) > _GPT2_LONG_MAX:
            scale = _GPT2_LONG_MAX / max(w, h)
            w, h = down16(w * scale), down16(h * scale)
            changed = True
        if not changed:
            break

    return f"{w}x{h}"


def _normalize_quality(q: str) -> str:
    """把 DALL-E 时代的 standard/hd 归一化为 GPT-Image 体系值，其余原样。"""
    return {"standard": "medium", "hd": "high"}.get(q, q)


# 官方画质档位，按价格从低到高排列；auto = 交给模型按提示词选档。
# 配置向导的画质下拉从这里取可选值与顺序。
GPT_IMAGE_QUALITIES = ("auto", "low", "medium", "high", "xhigh", "max")


def try_openai_image(prompt, w, h, seed, cfg, log):
    key = cfg.get("openai_key", "").strip()
    if not key:
        raise ProviderConfigError("需要 OpenAI API Key，请在「💎 付费接口配置」中填写")

    model = cfg.get("gpt_image_model", "").strip()
    if model not in GPT_IMAGE_MODELS:
        # 目录外的存量值（已关停的 gpt-image-1 / 1-mini / 1.5，2027-02-10
        # 关停的 gpt-image-2）与空值都归一化到默认，避免请求直接 404；下拉为只读，
        # 目录外值只会来自旧版本配置
        if model:
            log(f"[OpenAI] 模型 {model!r} 不在目录，已归一化到默认 {GPT_IMAGE_DEFAULT}")
        model = GPT_IMAGE_DEFAULT
    quality = _normalize_quality(str(cfg.get("gpt_image_quality", "auto") or "auto"))
    # 2.5 / 2.6 的 Flare·Sunburst 支持 xhigh 与 max；目录里已没有只到 high 的旧型号
    if quality not in GPT_IMAGE_QUALITIES:
        # 手改配置/旧值（standard/hd 已归一化）之外的脏值回落 auto，
        # 避免把非法枚举发给 API 换来一次 400。
        quality = "auto"
    size_str = _gpt2_size(w, h)  # 目录内全家族均支持任意尺寸
    ref_image = cfg.get("_ref_image")

    headers = {"Authorization": f"Bearer {key}"}

    # 计费请求已发出：此后任何瞬态失败都不得由 orchestrator 重试，
    # 否则同一张图会被重复提交、重复计费。
    mark_billed()

    if ref_image is not None:
        try:
            ref_bytes, ref_mime = normalize_reference_image(ref_image)
        except ValueError as exc:
            raise ProviderConfigError(f"OpenAI 图生图参考图格式不支持：{exc}") from exc
        ref_ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(ref_mime, "png")
        log(f"► OpenAI GPT-Image  图生图  质量={quality}  尺寸={size_str}")
        files = {"image": (f"ref.{ref_ext}", ref_bytes, ref_mime)}
        data = {"model": model, "prompt": prompt, "n": "1", "size": size_str, "quality": quality}
        resp = _get_session().post(
            "https://api.openai.com/v1/images/edits", headers=headers, files=files, data=data, timeout=180
        )
    else:
        log(f"► OpenAI GPT-Image  文生图  模型={GPT_IMAGE_NAMES.get(model, model)}  质量={quality}  尺寸={size_str}")
        resp = _get_session().post(
            "https://api.openai.com/v1/images/generations",
            headers={**headers, "Content-Type": "application/json"},
            json={"model": model, "prompt": prompt, "n": 1, "size": size_str, "quality": quality},
            timeout=120,
        )

    log(f"  状态: {resp.status_code}")
    if resp.status_code == 401:
        raise ProviderAuthError("OpenAI API Key 无效或已过期")
    if resp.status_code == 402:
        raise ProviderQuotaError("OpenAI 账户余额不足")
    if resp.status_code == 403:
        raise ProviderPolicyError(
            "OpenAI 拒绝访问 GPT-Image——首次使用该模型可能需要先在 "
            "platform.openai.com 后台完成 Organization Verification（组织验证）"
        )
    if resp.status_code == 429:
        raise ProviderRateLimitError("OpenAI 速率限制（HTTP 429）")
    if resp.status_code == 400:
        raise ProviderInvalidRequestError(f"GPT-Image 请求错误: {_safe_error_text(resp)}")
    if resp.status_code != 200:
        raise classify_http_error(resp.status_code, f"OpenAI 返回 {resp.status_code}: {_safe_error_text(resp)}")

    try:
        j = resp.json()
        data_items = j.get("data") or []
        b64 = data_items[0].get("b64_json", "") if data_items else ""
    except (ValueError, TypeError, AttributeError) as exc:
        # 200 已返回，请求已计费；响应畸形不能变成可重试的 transient
        raise ProviderInvalidResponseError(f"GPT-Image 响应解析失败: {exc}") from exc
    if not b64:
        raise ProviderInvalidResponseError("GPT-Image 返回数据中无图片")
    try:
        image_bytes = base64.b64decode(b64)
    except (ValueError, TypeError) as exc:
        raise ProviderInvalidResponseError(f"GPT-Image base64 解码失败: {exc}") from exc
    display_name = GPT_IMAGE_NAMES.get(model, model)
    log(f"  ✓ GPT-Image 成功 ({display_name}/{quality})")
    return image_bytes, f"OpenAI/{display_name}-{quality}"
