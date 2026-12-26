"""
services/providers/cloudflare_ai.py — Cloudflare Workers AI 接口
──────────────────────────────────────────────────────────────────
Cloudflare Workers AI 是 Cloudflare 托管的推理服务。
  · 免费额度：每天 10,000 neurons（所有模型共享，UTC 0 点重置）；
    付费档超出部分 $0.011 / 1,000 neurons
  · 无需信用卡，注册 Cloudflare 账号即可
  · 现役文生图模型（2026-12-26 按官方模型页、changelog 与价格页核对）：
      FLUX.2 [klein] 4B  蒸馏 4 步；每 MP 约 104 neurons，不足 1 MP 按 1 MP 计
      FLUX.2 [klein] 9B  首 MP 约 1,364 neurons，其后每 MP 约 182
      FLUX.2 [dev]       32B 旗舰；每 512×512 输出 tile 每步 37.5 neurons，
                         1024² 跑 25 步约 3,750
      FLUX.1-schnell     输入 schema 只有 prompt / steps，不接受尺寸与 seed
    SDXL-base / SDXL-Lightning / DreamShaper 已于 2026-11-20 下线（HTTP 410，
    error 5028），官方指定的替代是 FLUX.2 [klein] 9B
  · 注册地址：https://dash.cloudflare.com
  · 文档：https://developers.cloudflare.com/workers-ai/models/

配置参数：
  cf_account_id   — Cloudflare 账户 ID（dashboard 右侧栏可找到）
  cf_api_token    — API Token（需要 Workers AI Read 权限）
  获取 Token：https://dash.cloudflare.com/profile/api-tokens
    → Create Token → 选择 "Workers AI (Read)" 模板

请求格式（官方 changelog 的 REST 示例）：
  · FLUX.2 系走 multipart 表单，即使只有提示词；Klein 的步数固定为 4，
    接口不接受 steps；宽高范围 256–1920，支持 seed
  · FLUX.1-schnell 走 JSON，只带 prompt 与 steps（≤ 8）
API 响应：{"result": {"image": "<base64>"}, "success": true}
"""

import base64
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderRateLimitError,
    ProviderTransientError,
)
from services.providers._net import (
    fit_area,
    get_session as _get_session,
    safe_error_text as _safe_error_text,
    read_bounded as _read_bounded,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "cloudflare_ai",
    "name": "Cloudflare AI (每日免费额度)",
    "category": "free",
    "config_key": "cf_account_id",
    "extra_config_keys": ("cf_api_token",),  # 双凭证：Account ID + API Token
}


_API_BASE = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
_TIMEOUT = 120  # FLUX.2-dev 是全目录里最慢的模型，官方提示会明显慢于其他模型

# FLUX.2 系表单的宽高范围（官方 changelog）
_FORM_MIN_SIDE = 256
_FORM_MAX_SIDE = 1920
# 计费最低档：1 MP = 1024×1024。Klein 不足 1 MP 也按 1 MP 计，FLUX.2-dev 按
# 512 的 tile 数乘步数计——面积封顶在这，放大尺寸只会多扣免费额度
_FORM_AREA_SIDE = 1024

_CF_KLEIN_4B = "@cf/black-forest-labs/flux-2-klein-4b"
_CF_KLEIN_9B = "@cf/black-forest-labs/flux-2-klein-9b"
_CF_FLUX_2_DEV = "@cf/black-forest-labs/flux-2-dev"
_CF_FLUX_1_SCHNELL = "@cf/black-forest-labs/flux-1-schnell"

# (model_path, multipart, extra_fields)
#   multipart=True：FLUX.2 系走表单，带 width / height / seed
#   extra_fields：随请求一并下发的可选字段
#
# ── 标准模式：FLUX.2 Klein 4B（蒸馏 4 步，每 MP 约 104 neurons），FLUX.1-schnell 收尾 ──
_CF_MODELS = [
    (_CF_KLEIN_4B, True, {}),
    (_CF_FLUX_1_SCHNELL, False, {"steps": 8}),
]

# ── 高质量模式：Klein 9B → FLUX.2-dev（32B 旗舰，慢且吃额度）→ Klein 4B ──
# Klein 9B 是官方为下线的 SDXL 指定的替代；每 MP 的额度消耗只有
# FLUX.2-dev 的三分之一左右，排在前面
_CF_HQ_MODELS = [
    (_CF_KLEIN_9B, True, {}),
    (_CF_FLUX_2_DEV, True, {"steps": 25}),  # 官方示例步数
    (_CF_KLEIN_4B, True, {}),
]


def _form_size(w: int, h: int) -> tuple[int, int]:
    """请求尺寸 → FLUX.2 系表单的 width / height。"""
    sw, sh = fit_area(w, h, _FORM_AREA_SIDE, 16, _FORM_MIN_SIDE)
    long_, short = max(sw, sh), min(sw, sh)
    if long_ > _FORM_MAX_SIDE:
        short = max(_FORM_MIN_SIDE, int(short * _FORM_MAX_SIDE / long_ / 16 + 0.5) * 16)
        long_ = _FORM_MAX_SIDE
    return (long_, short) if sw >= sh else (short, long_)


def try_cloudflare_ai(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    """调用 Cloudflare Workers AI 图像生成接口。"""
    account_id = cfg.get("cf_account_id", "").strip()
    api_token = cfg.get("cf_api_token", "").strip()

    if not account_id or not api_token:
        raise ProviderConfigError(
            "需要 Cloudflare Account ID 和 API Token！\n"
            "注册：https://dash.cloudflare.com\n"
            "Token：https://dash.cloudflare.com/profile/api-tokens"
        )

    hq_mode = bool(cfg.get("variant_hq", False))
    model_list = _CF_HQ_MODELS if hq_mode else _CF_MODELS
    mode_tag = "HQ变体" if hq_mode else "标准"
    log(f"► Cloudflare Workers AI（免费 10K neurons/天）[{mode_tag}]…")

    auth = {"Authorization": f"Bearer {api_token}"}
    form_seed = str(seed % 2_147_483_647)

    last_error: Exception | None = None
    for model_path, multipart, extra in model_list:
        last_error = None  # 只保留最后一个模型的失败原因
        model_short = model_path.split("/")[-1]

        if multipart:
            # FLUX.2 系：multipart 表单，Content-Type 由 requests 填 boundary
            sw, sh = _form_size(w, h)
            log(f"  模型: {model_short}  {sw}×{sh}")
            form = {
                "prompt": (None, prompt),
                "width": (None, str(sw)),
                "height": (None, str(sh)),
                "seed": (None, form_seed),
            }
            for field, value in extra.items():
                form[field] = (None, str(value))
            request: dict = {"headers": dict(auth), "files": form}
        else:
            # FLUX.1-schnell：schema 只有 prompt / steps（additionalProperties=false）
            log(f"  模型: {model_short}  固定尺寸（接口不接受宽高与 seed）")
            payload = {"prompt": prompt, **extra}
            request = {"headers": {"Content-Type": "application/json", **auth}, "json": payload}

        url = _API_BASE.format(account_id=account_id, model=model_path)
        try:
            resp = _get_session().post(url, timeout=_TIMEOUT, **request)
        except requests.exceptions.ConnectionError as e:
            log(f"    网络错误: {e}，换模型…")
            continue
        except requests.exceptions.Timeout:
            log(f"    超时（{_TIMEOUT}s），换模型…")
            continue

        log(f"    状态: {resp.status_code}")

        if resp.status_code == 401:
            raise ProviderAuthError("Cloudflare API Token 无效，请检查设置")
        if resp.status_code == 403:
            raise ProviderConfigError(
                "Cloudflare Token 权限不足，需要 Workers AI Read 权限\n"
                "请前往 https://dash.cloudflare.com/profile/api-tokens 重新生成"
            )
        if resp.status_code == 429:
            log("    限速或当日免费额度已用完，等待 5s…")
            last_error = ProviderRateLimitError(
                "Cloudflare Workers AI 限速或当日免费额度已用完（HTTP 429）\n"
                "免费额度每天 00:00 UTC 重置；用量见 https://dash.cloudflare.com"
            )
            _wait(5, cfg)
            continue
        if resp.status_code == 410:
            # 官方弃用的模型自下线日起返回 410（error 5028）
            log("    410 模型已下线，换模型…")
            continue
        if resp.status_code in (400, 422):
            try:
                err = resp.json().get("errors", [{"message": _safe_error_text(resp)}])[0].get("message", "")
            except Exception:
                err = _safe_error_text(resp)
            log(f"    参数错误: {err}，换模型…")
            continue
        if resp.status_code != 200:
            log(f"    {resp.status_code}，换模型…")
            continue

        # Cloudflare 响应：{"result": {"image": "<base64>"}, "success": true}
        ct = resp.headers.get("Content-Type", "")

        # 部分模型直接返回图片二进制
        if "image" in ct:
            log(f"  ✓ Cloudflare/{model_short} 成功（直接图片）")
            return _read_bounded(resp), f"Cloudflare/{model_short}"

        try:
            j = resp.json()
        except Exception:
            log("    无法解析响应，换模型…")
            continue

        if not j.get("success", False):
            errors = j.get("errors", [])
            err_msg = errors[0].get("message", str(errors)) if errors else "未知错误"
            log(f"    API 返回 success=false: {err_msg}，换模型…")
            continue

        result = j.get("result", {})
        img_b64 = result.get("image", "")
        if not img_b64:
            # 有些模型直接把图片放在 result 字节里
            log("    未找到图片数据，换模型…")
            continue

        try:
            img_bytes = base64.b64decode(img_b64)
        except Exception as e:
            log(f"    base64 解码失败: {e}，换模型…")
            continue

        if len(img_bytes) < 1024:
            log("    图片数据过小，换模型…")
            continue

        log(f"  ✓ Cloudflare/{model_short} 成功，{len(img_bytes) // 1024}KB")
        return img_bytes, f"Cloudflare/{model_short}"

    if last_error is not None:
        raise last_error
    raise ProviderTransientError(
        "Cloudflare Workers AI 所有模型均失败\n"
        "请检查 Account ID / API Token，或访问 https://dash.cloudflare.com 查看服务状态。"
    )
