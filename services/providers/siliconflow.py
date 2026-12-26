"""
services/providers/siliconflow.py — 硅基流动接口  v4
──────────────────────────────────────────────────────
2026-12-26 按官方发行说明与价格页重排模型链：
  · FLUX.1-schnell / FLUX.1-dev / SDXL-base 已于 2025-03-06 下线（官方
    2025.02.27 公告），SDXL-Lightning 与 sdxl-turbo 也不在现役模型表——
    此前标准链的前三个模型每次都先吃失败才轮到可图
  · batch_size 字段 2026-09-30 起不再支持；guidance_scale / cfg 自
    2026-12-18 起只对此前支持它的老模型生效，新模型不下发
  · 现役生图模型（价格页「仅展示当前可用模型」）：Kolors 免费；
    Z-Image-Turbo ¥0.10/张；Z-Image、Qwen-Image、Qwen-Image-Edit(-2509)、
    MOSS-Image、SenseNova-U1.6-8B-MoT 各 ¥0.30/张

标准链先走免费的 Kolors，再退到最便宜的付费模型 Z-Image-Turbo；
高质量链（variant_hq）用 Qwen-Image / Z-Image / MOSS-Image，Kolors 收尾。
有推荐尺寸表的模型从表里取比例最接近的一项——官方「强烈建议使用对应
模型的推荐值」，MOSS-Image 更是仅支持表内取值。
"""

import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderQuotaError,
    ProviderTransientError,
)
from services.providers._net import (
    get_session as _get_session,
    fit_size,
    mark_billed as _mark_billed,
    reset_billed as _reset_billed,
    safe_get_image as _safe_get_image,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "siliconflow",
    "name": "硅基流动 SiliconFlow (★推荐)",
    "category": "free",
    "config_key": "sf_key",
}

# 官方 API 文档给出的推荐尺寸（宽, 高）
_QWEN_IMAGE_SIZES = ((1328, 1328), (1664, 928), (928, 1664), (1472, 1140), (1140, 1472), (1584, 1056), (1056, 1584))
_MOSS_IMAGE_SIZES = (
    (1024, 1024),
    (832, 1216),
    (1216, 832),
    (896, 1152),
    (1152, 896),
    (768, 1344),
    (1344, 768),
    (1568, 672),
)

# (model_id, steps, guidance, sizes)
#   guidance=None：新模型不吃 guidance_scale，不下发
#   sizes=None：没有推荐尺寸表，等比缩到长边 1024
#
# ── 标准模式：速度与质量平衡（单张生成）──────────────────────────
SF_STD_MODELS = [
    ("Kwai-Kolors/Kolors", 25, 5.0, None),  # 免费
    ("Tongyi-MAI/Z-Image-Turbo", 8, None, None),  # ¥0.10/张；蒸馏版 8 步出图
]

# ── 高质量模式：变体批量生成专用（variant_hq=True）──────────────
SF_HQ_MODELS = [
    ("Qwen/Qwen-Image", 20, None, _QWEN_IMAGE_SIZES),  # ¥0.30/张
    ("Tongyi-MAI/Z-Image", 20, None, None),  # ¥0.30/张；未蒸馏的完整模型
    ("OpenMOSS-Team/MOSS-Image", 20, None, _MOSS_IMAGE_SIZES),  # ¥0.30/张；中英文文字渲染
    ("Kwai-Kolors/Kolors", 30, 5.0, None),  # 免费收尾
]

# 高质量负向提示词（HQ 模式追加，降低瑕疵率）。只有仍吃 guidance_scale 的
# 老模型（Kolors）一并下发——新模型的负向提示词语义未在文档里说明。
_HQ_NEGATIVE = (
    "blurry, low quality, low resolution, pixelated, noisy, grainy, "
    "distorted, deformed, ugly, bad anatomy, bad proportions, "
    "watermark, text, logo, signature, extra limbs, missing limbs, "
    "out of focus, overexposed, underexposed, flat lighting"
)


def _image_size(w: int, h: int, allowed) -> str:
    """请求尺寸 → 接口的 image_size。

    有推荐尺寸表时取与请求比例最接近的一项；否则等比缩放到长边 1024
    （16 的倍数）——分别钳制两边会把 1920×1080 压成方图。
    """
    if allowed:
        ratio = max(1, int(w)) / max(1, int(h))
        aw, ah = min(allowed, key=lambda size: abs(size[0] / size[1] - ratio))
        return f"{aw}x{ah}"
    sw, sh = fit_size(w, h, 1024, 16, 16)
    return f"{sw}x{sh}"


def try_siliconflow(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("sf_key", "").strip()
    if not key:
        raise ProviderConfigError(
            "需要硅基流动 API Key！请在「⚙ 设置」中填写。\n注册地址：https://cloud.siliconflow.cn"
        )

    # 根据是否为高质量变体模式选择不同模型列表
    hq_mode = bool(cfg.get("variant_hq", False))
    model_list = SF_HQ_MODELS if hq_mode else SF_STD_MODELS
    mode_tag = "HQ变体" if hq_mode else "标准"
    log(f"► 硅基流动 SiliconFlow（{mode_tag}模式）…")

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    for model_id, steps, guidance, sizes in model_list:
        image_size = _image_size(w, h, sizes)
        log(
            f"  模型: {model_id.split('/')[-1]}  {image_size}  steps={steps}"
            + (f"  guidance={guidance}" if guidance is not None else "")
        )

        payload = {
            "model": model_id,
            "prompt": prompt,
            "image_size": image_size,
            "num_inference_steps": steps,
            "seed": seed % 2_147_483_647,
        }
        if guidance is not None:
            payload["guidance_scale"] = guidance
            if hq_mode:
                payload["negative_prompt"] = _HQ_NEGATIVE

        # 提交即可能消耗额度：此后的瞬态失败由包装层关闭重试，避免重复提交
        _mark_billed()
        try:
            resp = _get_session().post(
                "https://api.siliconflow.cn/v1/images/generations", headers=headers, json=payload, timeout=90
            )
        except requests.exceptions.ConnectionError as e:
            raise ProviderTransientError(f"无法连接硅基流动: {e}")

        log(f"    状态: {resp.status_code}")

        if resp.status_code == 401:
            raise ProviderAuthError("硅基流动 API Key 无效")
        if resp.status_code == 402:
            raise ProviderQuotaError("硅基流动余额不足")
        if resp.status_code == 429:
            wait = 3 if hq_mode else 2
            log(f"    速率限制，等待 {wait}s…")
            _reset_billed()  # 请求被拒收，没有计费
            _wait(wait, cfg)
            continue
        if resp.status_code in (400, 422):
            log("    参数错误，换模型…")
            continue
        if resp.status_code != 200:
            log(f"    {resp.status_code}，换模型…")
            continue

        j = resp.json()
        # 官方当前响应容器为 data[].url；images[] 为历史字段，留作兼容后备
        items = j.get("data") or j.get("images") or []
        if not items:
            log("    无图片，换模型…")
            continue
        img_url = items[0].get("url", "")
        if not img_url:
            log("    无 URL，换模型…")
            continue

        inf_time = j.get("timings", {}).get("inference", "?")
        log(f"  ✓ 成功，推理耗时 {inf_time}s，下载中…")
        data = _safe_get_image(img_url, timeout=60)
        return data, f"硅基流动/{model_id.split('/')[-1]}"

    raise ProviderTransientError("硅基流动全部模型均失败")
