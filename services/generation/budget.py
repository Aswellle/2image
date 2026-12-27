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

from config.model_catalog import GEMINI_NB_PRO
from config.settings import APP_DIR

log = logging.getLogger(__name__)

SPEND_FILE = os.path.join(APP_DIR, "spend.json")

# 估算单价（USD / 张）。取各供应商现役默认模型 1024x1024 档的公开定价
# 近似值，偏高取整 —— 预算守卫宁可早停。新付费供应商接入时在此补一行；
# 模型换代时同步校准锚点名与单价（v2.10 校准：FLUX.2 单价高于 1.1 代）。
PRICING_USD_PER_IMAGE: dict[str, float] = {
    "openai_image": 0.05,  # gpt-image-2.6-sunburst（1024²：medium $0.043、high $0.053）
    "stability_ai": 0.04,  # 已退役：单价只用于历史记录与当日台账的费用估算
    "replicate_flux": 0.06,  # flux-3.1-image（quality 档 1MP $0.03、2MP $0.042、4MP $0.06）
    # 官方价格矩阵：基础版各档 $0.02；默认的 2.0 按分辨率计价——1k $0.04、2k $0.06，
    # 界面多数横图尺寸会请求 2k，按高的取
    "xai_grok": 0.06,
    "ideogram": 0.08,  # ideogram-4-6（low $0.03 / medium $0.06 / high $0.10，4K 档加倍）
    "fal_flux": 0.06,  # FLUX 3.1 / fal-ai/flux-2-pro（fal 页面单价未能静态核实，沿用旧估值）
    "recraft": 0.04,  # recraftv4_1
    "bfl_flux": 0.06,  # flux-3.1-image（quality 档 1MP $0.030、2MP $0.042、4MP $0.060）
    "minimax_image": 0.05,  # H3-Image
    "gemini_nano_banana_pro": 0.15,  # Gemini 3 Pro Image
    "volcengine_ark": 0.05,  # Seedream 5.5
}

# 不在定价表中的付费接口按此兜底估算
FALLBACK_ESTIMATE = 0.05

# 已退役的付费/商业接口：模块与注册表项都已移除，不再参与路由与预算拦截，但
# 历史记录与当天台账（spend.json 只留当天）里可能还有它们的条目——累计与
# 估算仍按付费口径计入，否则一次升级会让「今日已花」和累计估算凭空变少。
RETIRED_PAID_PROVIDERS: frozenset[str] = frozenset({"stability_ai"})

# ── 免费档超额计费（独立预算桶）─────────────────────────────────
# 以下接口按 free 分类（自动路由默认可用），可能产生按量费用：多数有
# 免费额度、用尽后计费；Gemini 与 ModelsLab 的官方图像接口已无免费层，
# 每次调用都计费。它们不进入 paid/commercial 预算桶，而是单独累计到
# free_overage_daily_budget_usd：默认 0 = 不启用，保持历史行为。
# 新增有免费额度但可能超额的接口时在此登记。
OVERAGE_PROVIDERS: frozenset[str] = frozenset(
    {
        "siliconflow",
        "gemini",
        "openrouter",
        "segmind",
        "modelslab",
        "bria_ai",  # 100 次免费调用用完后按量计费
        "dashscope_qwen",  # wan2.7 的 50 张免费额度用完后按张计费
    }
)

# 超额单价无稳定公开锚点（各接口额度与计价差异大），统一按保守值估算，
# 仅用于预算守卫，不构成账单依据。
OVERAGE_ESTIMATE_USD = 0.05

# history.provider 展示串前缀（provider 返回，可带 "/模型名" 后缀）→ stable id。
# 与 PRICING_USD_PER_IMAGE 并列维护：新供应商接入/返回格式变更时在此补一行。
# 取最长前缀匹配，避免 "Gemini/" 误吞 "Gemini/Nano-Banana-Pro"。
_DISPLAY_PREFIX_TO_ID: dict[str, str] = {
    "Pollinations/": "pollinations",
    "硅基流动/": "siliconflow",
    "Gemini/Nano-Banana-Pro": "gemini_nano_banana_pro",
    "Gemini/": "gemini",
    "Cloudflare/": "cloudflare_ai",
    # 已退役接口的展示串前缀保留：历史记录的费用估算、按接口筛选仍要用
    "TogetherAI/": "together_ai",
    "StabilityAI/": "stability_ai",
    "OpenRouter/": "openrouter",
    "HuggingFace/": "huggingface",
    "StableHorde/": "stablehorde",
    "Segmind/": "segmind",
    "ModelsLab/": "modelslab",
    "BriaAI/": "bria_ai",
    "DashScope/": "dashscope_qwen",
    "OpenAI/": "openai_image",
    "Replicate/": "replicate_flux",
    "xAI/": "xai_grok",
    "BFL/": "bfl_flux",
    "fal.ai/": "fal_flux",
    "Ideogram/": "ideogram",
    "Recraft/": "recraft",
    "MiniMax/": "minimax_image",
    "豆包/": "volcengine_ark",
}

# Nano Banana Pro 有两条入口（免费档 Gemini 的下拉里可选 Pro，付费档有独立入口）：
# 同一个模型经哪条入口出图都是同一个价，计费跟模型走、不按入口。经免费档入口
# 出的 Pro 图在历史记录里是带模型名的展示串，估算时归到 Pro 的定价上
_PRO_DISPLAY = f"Gemini/{GEMINI_NB_PRO}"
_PRO_PRICED_AS = "gemini_nano_banana_pro"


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


def _pricing_id(provider_id: str, cfg: dict | None) -> str:
    """估算费用时按哪个 id 查单价：默认是接口自己。

    免费档 Gemini 的下拉里选了 Nano Banana Pro 时按 Pro 的单价——经哪条
    入口出图都是这个价，超额预算守卫要按真实的量级预占。
    """
    if provider_id == "gemini" and (cfg or {}).get("gemini_model") == GEMINI_NB_PRO:
        return _PRO_PRICED_AS
    return provider_id


def estimate_cost(provider_id: str, cfg: dict | None = None) -> float:
    """单张图估算成本（USD）：付费按定价表，免费档超额按保守估价。"""
    priced_as = _pricing_id(provider_id, cfg)
    price = PRICING_USD_PER_IMAGE.get(priced_as)
    if price is not None:
        return price
    if priced_as in OVERAGE_PROVIDERS:
        return OVERAGE_ESTIMATE_USD
    return FALLBACK_ESTIMATE


def estimate_history_cost() -> dict:
    """基于全部生成记录的累计估算花费（USD）。

    history.provider 存展示串（provider 自定义格式，可带 "/模型" 后缀），
    经 _DISPLAY_PREFIX_TO_ID 最长前缀映射回 stable id 再查单价表；免费档
    Gemini 下拉里选 Pro 出的图按模型名归到 Pro 的定价上（见 _PRO_DISPLAY）。
    免费接口计 0，已退役的付费接口照常计入。台账（spend.json）只保留
    当天，历史花费只能这样估算——返回值是参考值，不是账单依据。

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
        clean = display.strip()
        pid = _PRO_PRICED_AS if clean == _PRO_DISPLAY else resolve_display_to_id(clean)
        if pid:
            by_id[pid] = by_id.get(pid, 0) + cnt

    by_provider: dict[str, dict] = {}
    total_usd = 0.0
    paid_count = 0
    for pid, cnt in by_id.items():
        if not is_billed_as_paid(pid):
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


def is_billed_as_paid(provider_id: str) -> bool:
    """是否按付费口径计费：现役付费/商业接口，加上已退役的付费接口。

    只用于汇总台账与历史记录（今日已花、累计估算）；路由与预算拦截仍看
    is_paid——已退役的接口不会再发出请求。
    """
    return is_paid(provider_id) or provider_id in RETIRED_PAID_PROVIDERS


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


def _bucket_total(predicate) -> float:
    data = _prune(load_spend())
    return float(sum(value for pid, value in data.get(_today(), {}).items() if predicate(pid)))


def spent_today(cfg: dict | None = None) -> float:
    """今日已记录的付费/商业估算消耗（USD），不含免费档超额桶；已退役付费接口的当日条目照常计入。"""
    return _bucket_total(is_billed_as_paid)


def spent_today_overage(cfg: dict | None = None) -> float:
    """今日已记录的免费档超额估算消耗（USD）。"""
    return _bucket_total(lambda pid: pid in OVERAGE_PROVIDERS)


def _bucket(provider_id: str, cfg: dict) -> str | None:
    """这个接口的消耗记入哪个预算桶；None = 不记账。

    真正免费的接口不记账；免费档超额桶没启用（预算为默认的 0）时，
    超额接口也保持「不写台账」的历史行为。
    """
    if is_paid(provider_id):
        return "paid"
    if provider_id in OVERAGE_PROVIDERS and overage_daily_budget(cfg) > 0:
        return "overage"
    return None


def _total_in(day: dict, bucket: str) -> float:
    members = is_billed_as_paid if bucket == "paid" else (lambda pid: pid in OVERAGE_PROVIDERS)
    return float(sum(value for pid, value in day.items() if members(pid)))


def record_spend(provider_id: str, cfg: dict | None = None) -> float:
    """把一次估算消耗记入台账，返回该桶今日累计（USD）。

    付费/商业接口计入 paid 桶；免费档超额接口仅在
    ``free_overage_daily_budget_usd > 0``（启用）时计入 overage 桶。
    发请求之前的记账走 ``reserve()``（带预算检查）；这里只负责累加。
    """
    cfg = cfg or {}
    bucket = _bucket(provider_id, cfg)
    if bucket is None:
        return spent_today(cfg)
    with _LOCK:
        data = _prune(load_spend())
        day = data.setdefault(_today(), {})
        day[provider_id] = round(day.get(provider_id, 0.0) + estimate_cost(provider_id, cfg), 4)
        _save_spend(data)
        total = _total_in(day, bucket)
    log.debug("Budget[%s]: %s +$%.2f → today $%.2f", bucket, provider_id, estimate_cost(provider_id, cfg), total)
    return total


def reserve(provider_id: str, cfg: dict | None = None) -> bool:
    """发请求之前预占一次估算消耗；预占后会超出预算时返回 False，且不记账。

    检查与记账在同一把锁内完成：并发的多个任务不能都赶在第一笔记账
    之前通过检查。预算比一张图的估算还小时，当天第一张照常放行
    （与此前「达到上限才拦」的口径一致）；预算为 0 表示不限。
    """
    cfg = cfg or {}
    bucket = _bucket(provider_id, cfg)
    if bucket is None:
        return True
    cost = estimate_cost(provider_id, cfg)
    with _LOCK:
        data = _prune(load_spend())
        day = data.setdefault(_today(), {})
        total = _total_in(day, bucket)
        limit = daily_budget(cfg) if bucket == "paid" else overage_daily_budget(cfg)
        if limit > 0 and total > 0 and total + cost > limit + 1e-9:
            log.info(
                "Budget[%s]: %s refused, $%.2f spent + $%.2f would exceed $%.2f",
                bucket,
                provider_id,
                total,
                cost,
                limit,
            )
            return False
        day[provider_id] = round(day.get(provider_id, 0.0) + cost, 4)
        _save_spend(data)
        return True


def release(provider_id: str, cfg: dict | None = None) -> None:
    """归还 ``reserve()`` 的预占：请求被服务端明确拒收，或者根本没有发出去。"""
    cfg = cfg or {}
    if _bucket(provider_id, cfg) is None:
        return
    with _LOCK:
        data = _prune(load_spend())
        day = data.setdefault(_today(), {})
        if provider_id not in day:  # 预占发生在昨天：那一页已经翻过去了
            return
        day[provider_id] = round(max(0.0, day.get(provider_id, 0.0) - estimate_cost(provider_id, cfg)), 4)
        _save_spend(data)


def bucket_total(provider_id: str, cfg: dict | None = None) -> float:
    """该接口所在预算桶的今日累计（USD）；不记账的接口返回 0。"""
    cfg = cfg or {}
    bucket = _bucket(provider_id, cfg)
    if bucket is None:
        return 0.0
    return spent_today(cfg) if bucket == "paid" else spent_today_overage(cfg)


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


def overage_daily_budget(cfg: dict) -> float:
    """免费档超额日预算（USD）；<=0（默认 0）表示不启用。

    与付费预算一致：键存在但值非法时 fail-closed 到 2.0，避免手改
    配置把超额守卫静默关掉。
    """
    if "free_overage_daily_budget_usd" not in cfg:
        return 0.0
    raw = cfg.get("free_overage_daily_budget_usd")
    parsed = parse_budget_input(raw, default=None)
    if parsed is None:
        log.warning("Invalid free_overage_daily_budget_usd=%r; falling back to 2.0", raw)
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


def over_overage_budget(cfg: dict) -> bool:
    """免费档超额桶是否已达/超过预算（默认 0 = 不启用 → 永不超）。"""
    limit = overage_daily_budget(cfg)
    if limit <= 0:
        return False
    return spent_today_overage(cfg) >= limit


def filter_by_budget(order: list[str], cfg: dict) -> list[str]:
    """预算过滤：超预算时从自动路由中剔除对应桶的接口。

    付费桶超限 → 剔除付费/商业接口；免费档超额桶超限 → 只剔除
    OVERAGE_PROVIDERS，真正免费的接口（如 Pollinations）保留。
    """
    paid_over = over_budget(cfg)
    overage_over = over_overage_budget(cfg)
    if not paid_over and not overage_over:
        return order

    def _allowed(pid: str) -> bool:
        if paid_over and is_paid(pid):
            return False
        if overage_over and pid in OVERAGE_PROVIDERS:
            return False
        return True

    kept = [pid for pid in order if _allowed(pid)]
    if len(kept) != len(order):
        if paid_over:
            log.info("Paid budget reached ($%.2f): paid providers excluded", spent_today(cfg))
        if overage_over:
            log.info("Free overage budget reached ($%.2f): overage providers excluded", spent_today_overage(cfg))
    return kept
