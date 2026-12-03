"""
services/generation/budget.py — 付费预算守卫（PAY-001 后半）
────────────────────────────────────────────────────────────
"保存了 Key" ≠ "授权无限消费"。本模块按天累计付费接口的
**估算**消耗（USD），超过日预算时：

  · 自动路由：直接把付费/商业接口从候选中剔除（静默降级到免费）
  · 显式选择付费接口：由 GenerationController 弹窗阻断

存储：~/2image/spend.json（按天分桶，启动/记录时清理过期天）。
单价为保守近似的**估算值**，仅用于预算守卫，不构成账单依据。
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from datetime import datetime

from config.settings import APP_DIR

log = logging.getLogger(__name__)

SPEND_FILE = os.path.join(APP_DIR, "spend.json")

# 估算单价（USD / 张）。取各供应商现役默认模型 1024x1024 档的公开定价
# 近似值，偏高取整 —— 预算守卫宁可早停。新付费供应商接入时在此补一行；
# 模型换代时同步校准锚点名与单价（v2.10 校准：FLUX.2 单价高于 1.1 代）。
PRICING_USD_PER_IMAGE: dict[str, float] = {
    "openai_image": 0.05,  # gpt-image-2
    "stability_ai": 0.04,  # core
    "replicate_flux": 0.06,  # flux-2-pro
    "xai_grok": 0.03,  # grok-imagine-image-2.0
    "ideogram": 0.08,
    "fal_flux": 0.06,  # fal-ai/flux-2-pro
    "recraft": 0.04,  # recraftv4_1
    "bfl_flux": 0.06,  # flux-2-pro
    "minimax_image": 0.05,  # H3-Image
    "gemini_nano_banana_pro": 0.15,  # Gemini 3 Pro Image
    "volcengine_ark": 0.05,  # Seedream 5.5
}

# 不在定价表中的付费接口按此兜底估算
FALLBACK_ESTIMATE = 0.05

# history.provider 展示串前缀（provider 返回，可带 "/模型名" 后缀）→ stable id。
# 与 PRICING_USD_PER_IMAGE 并列维护：新供应商接入/返回格式变更时在此补一行。
# 取最长前缀匹配，避免 "Gemini/" 误吞 "Gemini/Nano-Banana-Pro"。
_DISPLAY_PREFIX_TO_ID: dict[str, str] = {
    "Pollinations/": "pollinations",
    "硅基流动/": "siliconflow",
    "Gemini/Nano-Banana-Pro": "gemini_nano_banana_pro",
    "Gemini/": "gemini",
    "Cloudflare/": "cloudflare_ai",
    "TogetherAI/": "together_ai",
    "OpenRouter/": "openrouter",
    "HuggingFace/": "huggingface",
    "StableHorde/": "stablehorde",
    "Segmind/": "segmind",
    "ModelsLab/": "modelslab",
    "BriaAI/": "bria_ai",
    "DashScope/": "dashscope_qwen",
    "OpenAI/": "openai_image",
    "StabilityAI/": "stability_ai",
    "Replicate/": "replicate_flux",
    "xAI/": "xai_grok",
    "BFL/": "bfl_flux",
    "fal.ai/": "fal_flux",
    "Ideogram/": "ideogram",
    "Recraft/": "recraft",
    "MiniMax/": "minimax_image",
    "豆包/": "volcengine_ark",
}


def resolve_display_to_id(display: str) -> str | None:
    """历史记录的展示串 → stable id（最长前缀匹配；未识别返回 None）。"""
    clean = display.strip()
    if not clean:
        return None
    from services.generation.provider_manifest import LEGACY_NAME_TO_ID

    # 旧版历史可能存完整遗留展示名（不含 "/模型" 后缀）
    if clean in LEGACY_NAME_TO_ID:
        return LEGACY_NAME_TO_ID[clean]
    best: tuple[int, str] | None = None
    for prefix, pid in _DISPLAY_PREFIX_TO_ID.items():
        if clean == prefix.rstrip("/") or clean.startswith(prefix):
            if best is None or len(prefix) > best[0]:
                best = (len(prefix), pid)
    return best[1] if best else None


_LOCK = threading.Lock()


def estimate_cost(provider_id: str) -> float:
    """单张图估算成本（USD）；免费接口返回 0。"""
    return PRICING_USD_PER_IMAGE.get(provider_id, FALLBACK_ESTIMATE)


def estimate_history_cost() -> dict:
    """基于全部生成记录的累计估算花费（USD）。

    history.provider 存展示串（provider 自定义格式，可带 "/模型" 后缀），
    经 _DISPLAY_PREFIX_TO_ID 最长前缀映射回 stable id 再查单价表；
    免费接口计 0。台账（spend.json）只保留当天，历史花费只能这样
    估算——返回值是参考值，不是账单依据。

    Returns
    -------
    {"total": 总估算, "paid_count": 付费张数, "avg": 单图均价,
     "count": 总张数, "by_provider": {stable_id: {"count": n, "usd": 估算}}}
    """
    from data.repository import get_provider_counts

    by_id: dict[str, int] = {}
    total_count = 0
    for display, cnt in get_provider_counts().items():
        total_count += cnt
        pid = resolve_display_to_id(display)
        if pid:
            by_id[pid] = by_id.get(pid, 0) + cnt

    by_provider: dict[str, dict] = {}
    total_usd = 0.0
    paid_count = 0
    for pid, cnt in by_id.items():
        if not is_paid(pid):
            continue
        usd = estimate_cost(pid) * cnt
        paid_count += cnt
        total_usd += usd
        by_provider[pid] = {"count": cnt, "usd": round(usd, 2)}

    avg = total_usd / paid_count if paid_count else 0.0
    return {
        "total": round(total_usd, 2),
        "paid_count": paid_count,
        "avg": round(avg, 3),
        "count": total_count,
        "by_provider": by_provider,
    }


def is_paid(provider_id: str) -> bool:
    """是否付费/商业供应商（按注册表分类）。"""
    from services.providers import ALL_PROVIDERS, FREE_PROVIDERS

    return provider_id in ALL_PROVIDERS and provider_id not in FREE_PROVIDERS


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def load_spend() -> dict:
    """读取 spend.json；结构 {"YYYY-MM-DD": {"provider_id": usd}}。"""
    try:
        with open(SPEND_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_spend(data: dict) -> None:
    try:
        os.makedirs(APP_DIR, mode=0o700, exist_ok=True)
        tmp = SPEND_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SPEND_FILE)  # 原子写
    except OSError as exc:
        log.warning("Failed to persist spend ledger: %s", exc)


def _valid_amount(value) -> float | None:
    """把台账里的金额规范化为 >=0 的有限浮点数；非法值返回 None。

    spend.json 可能被手工编辑或半截写入；非法值若直接参与求和会抛
    TypeError/ValueError，进而让主界面的自动路由计算整体失败。
    """
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return num


def _prune(data: dict) -> dict:
    """只保留今天，并清洗掉非数值/非有限/负数条目。"""
    today = _today()
    bucket = data.get(today)
    if not isinstance(bucket, dict):
        return {}
    clean = {}
    for provider_id, amount in bucket.items():
        value = _valid_amount(amount)
        if value is not None:
            clean[str(provider_id)] = value
    return {today: clean}


def spent_today(cfg: dict | None = None) -> float:
    """今日已记录的付费估算消耗（USD）。"""
    data = _prune(load_spend())
    return float(sum(data.get(_today(), {}).values()))


def record_spend(provider_id: str, cfg: dict | None = None) -> float:
    """成功生成后记录一次估算消耗，返回今日累计（USD）。免费接口为 no-op。"""
    if not is_paid(provider_id):
        return spent_today(cfg)
    cost = estimate_cost(provider_id)
    with _LOCK:
        data = _prune(load_spend())
        day = data.setdefault(_today(), {})
        day[provider_id] = round(day.get(provider_id, 0.0) + cost, 4)
        _save_spend(data)
    total = float(sum(data[_today()].values()))
    log.debug("Budget: %s +$%.2f → today $%.2f", provider_id, cost, total)
    return total


def daily_budget(cfg: dict) -> float:
    """日预算上限（USD）；<=0 表示不限。

    缺失该键时保持历史语义 0（不限）；键存在但值非法（nan/inf/负数/
    非数字）时按项目默认 2.0 处理（fail-closed），避免一次手改配置
    就把付费预算守卫静默关掉。
    """
    if "paid_daily_budget_usd" not in cfg:
        return 0.0
    raw = cfg.get("paid_daily_budget_usd")
    parsed = parse_budget_input(raw, default=None)
    if parsed is None:
        log.warning("Invalid paid_daily_budget_usd=%r; falling back to 2.0", raw)
        return 2.0
    return parsed


def parse_budget_input(value, default: float | None = None) -> float | None:
    """把用户输入的预算值规范化为 >=0 的有限浮点数。

    非数字、nan、inf 与负数均视为非法：``default`` 为 None 时返回 None
    （调用方提示用户重填），否则返回 ``default``（用于向导初始化显示）。
    非有限值必须在入口拦截——``over_budget`` 对 nan/inf 恒为 False，
    会让预算守卫静默失效。
    """
    try:
        num = float(str(value).strip() or "0")
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num) or num < 0:
        return default
    return num


def over_budget(cfg: dict) -> bool:
    """今日消耗是否已达/超过日预算（预算<=0 = 不限 → 永不超）。"""
    limit = daily_budget(cfg)
    if limit <= 0:
        return False
    return spent_today(cfg) >= limit


def filter_by_budget(order: list[str], cfg: dict) -> list[str]:
    """预算过滤：超预算时把付费接口从自动路由候选中剔除（免费不受影响）。"""
    if not over_budget(cfg):
        return order
    kept = [pid for pid in order if not is_paid(pid)]
    if len(kept) != len(order):
        log.info("Budget reached ($%.2f): paid providers excluded from auto route", spent_today(cfg))
    return kept
