"""tests/test_budget.py — PAY-001 预算计费器行为回归。"""

import json

import pytest

from services.generation import budget


@pytest.fixture()
def tmp_spend(tmp_path, monkeypatch):
    spend_file = tmp_path / "spend.json"
    monkeypatch.setattr(budget, "SPEND_FILE", str(spend_file))
    return spend_file


def test_estimate_cost_known_and_fallback():
    assert budget.estimate_cost("openai_image") > 0
    assert budget.estimate_cost("totally_unknown_paid") == budget.FALLBACK_ESTIMATE


def test_is_paid_classification():
    assert budget.is_paid("openai_image")
    assert budget.is_paid("ideogram")
    assert not budget.is_paid("pollinations")
    assert not budget.is_paid("siliconflow")
    assert not budget.is_paid("nonexistent")


def test_record_spend_accumulates(tmp_spend):
    cfg = {"paid_daily_budget_usd": 2.0}
    assert budget.record_spend("openai_image", cfg) == pytest.approx(0.05)
    total = budget.record_spend("openai_image", cfg)
    assert total == pytest.approx(0.10)
    data = json.loads(tmp_spend.read_text(encoding="utf-8"))
    assert list(data.values())[0]["openai_image"] == pytest.approx(0.10)


def test_record_spend_ignores_free_providers(tmp_spend):
    cfg = {"paid_daily_budget_usd": 2.0}
    before = budget.spent_today(cfg)
    budget.record_spend("pollinations", cfg)
    budget.record_spend("siliconflow", cfg)
    assert budget.spent_today(cfg) == before
    assert not tmp_spend.exists() and before == 0.0


def test_over_budget_semantics(tmp_spend):
    # 预算 0 = 不限
    assert not budget.over_budget({"paid_daily_budget_usd": 0})
    assert not budget.over_budget({})
    # 达到上限 → over
    cfg = {"paid_daily_budget_usd": 0.08}
    budget.record_spend("openai_image", cfg)  # 0.05
    assert not budget.over_budget(cfg)
    budget.record_spend("openai_image", cfg)  # 0.10 >= 0.08
    assert budget.over_budget(cfg)


def test_filter_by_budget_strips_paid_keeps_free(tmp_spend):
    cfg = {"paid_daily_budget_usd": 0.01}
    budget.record_spend("openai_image", cfg)  # 0.05 >= 0.01 → over
    order = ["openai_image", "siliconflow", "pollinations"]
    filtered = budget.filter_by_budget(order, cfg)
    assert filtered == ["siliconflow", "pollinations"]


def test_filter_by_budget_noop_when_under(tmp_spend):
    cfg = {"paid_daily_budget_usd": 100.0}
    order = ["openai_image", "pollinations"]
    assert budget.filter_by_budget(order, cfg) == order


def test_spent_today_tolerates_malformed_ledger(tmp_spend):
    """spend.json 被手改/半截写入时不得让路由计算崩溃。"""
    import math

    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")
    tmp_spend.write_text(
        json.dumps(
            {
                today: {
                    "openai_image": "oops",
                    "ideogram": None,
                    "recraft": float("nan"),
                    "bfl_flux": -1,
                    "minimax_image": 0.25,
                }
            }
        ),
        encoding="utf-8",
    )
    assert budget.spent_today({}) == pytest.approx(0.25)
    assert math.isfinite(budget.spent_today({}))


def test_invalid_daily_budget_fails_closed(tmp_spend):
    """nan/inf/非数字预算不得退化成“不限”，否则守卫静默失效。"""
    assert budget.daily_budget({"paid_daily_budget_usd": "nan"}) == 2.0
    assert budget.daily_budget({"paid_daily_budget_usd": "inf"}) == 2.0
    assert budget.daily_budget({"paid_daily_budget_usd": "abc"}) == 2.0
    # 缺失键保持历史语义：0 = 不限
    assert budget.daily_budget({}) == 0.0
    # 合法 0 仍是用户显式选择的不限
    assert budget.daily_budget({"paid_daily_budget_usd": 0}) == 0.0


def test_router_excludes_paid_when_over_budget(tmp_spend):
    from services.generation.router import get_provider_order

    cfg = {"sf_key": "sk", "openai_key": "sk", "paid_auto_opt_in": True, "paid_daily_budget_usd": 0.01}
    budget.record_spend("openai_image", cfg)
    order = get_provider_order("banner 标题", cfg)
    assert "openai_image" not in order
    assert "siliconflow" in order  # 免费兜底仍在


def test_overage_bucket_disabled_by_default(tmp_spend):
    """默认 0 = 不启用：免费接口不写台账，行为与旧版一致。"""
    cfg = {"paid_daily_budget_usd": 2.0}
    assert budget.record_spend("siliconflow", cfg) == 0.0
    assert budget.spent_today_overage(cfg) == 0.0
    assert not tmp_spend.exists()


def test_overage_bucket_records_separately(tmp_spend):
    cfg = {"free_overage_daily_budget_usd": 0.01}
    total = budget.record_spend("siliconflow", cfg)
    assert total == pytest.approx(budget.OVERAGE_ESTIMATE_USD)
    assert budget.spent_today_overage(cfg) == pytest.approx(budget.OVERAGE_ESTIMATE_USD)
    # 不污染付费桶，也不触发付费预算
    assert budget.spent_today(cfg) == 0.0
    assert not budget.over_budget(cfg)
    assert budget.over_overage_budget(cfg)


def test_filter_by_budget_drops_only_overage_providers(tmp_spend):
    cfg = {"free_overage_daily_budget_usd": 0.01}
    budget.record_spend("siliconflow", cfg)  # 0.05 >= 0.01 → overage 超限
    order = ["siliconflow", "gemini", "pollinations", "openai_image"]
    assert budget.filter_by_budget(order, cfg) == ["pollinations", "openai_image"]


def test_overage_budget_invalid_fails_closed(tmp_spend):
    assert budget.overage_daily_budget({"free_overage_daily_budget_usd": "nan"}) == 2.0
    assert budget.overage_daily_budget({"free_overage_daily_budget_usd": "abc"}) == 2.0
    assert budget.overage_daily_budget({}) == 0.0
    assert budget.overage_daily_budget({"free_overage_daily_budget_usd": 0}) == 0.0


def test_estimate_cost_overage_uses_conservative_value():
    assert budget.estimate_cost("siliconflow") == budget.OVERAGE_ESTIMATE_USD
    assert budget.estimate_cost("openrouter") == budget.OVERAGE_ESTIMATE_USD


PRO_VIA_FREE_ENTRY = {"gemini_model": "gemini-3-pro-image"}


def test_estimate_cost_follows_the_model_on_the_free_tier_entry():
    """Nano Banana Pro 双入口：免费档 Gemini 的下拉里选了 Pro，就按 Pro 的单价估算。

    两条入口出图与单价相同，差别只在预算口径；估算要是还按免费档的保守值，
    超额预算守卫就会少预占一半以上。
    """
    pro_price = budget.PRICING_USD_PER_IMAGE["gemini_nano_banana_pro"]
    assert budget.estimate_cost("gemini", PRO_VIA_FREE_ENTRY) == pro_price
    # 其他模型、不传 cfg 时仍是免费档超额的保守估价
    assert budget.estimate_cost("gemini", {"gemini_model": "gemini-nano-banana-3"}) == budget.OVERAGE_ESTIMATE_USD
    assert budget.estimate_cost("gemini") == budget.OVERAGE_ESTIMATE_USD


def test_overage_guard_reserves_the_pro_price_on_the_free_tier_entry(tmp_spend):
    """超额预算只够一张 Pro：第二笔在发出之前被拦下，台账按 Pro 单价记。"""
    price = budget.PRICING_USD_PER_IMAGE["gemini_nano_banana_pro"]
    cfg = {**PRO_VIA_FREE_ENTRY, "free_overage_daily_budget_usd": price}
    assert budget.reserve("gemini", cfg) is True
    assert budget.spent_today_overage(cfg) == pytest.approx(price)
    assert budget.reserve("gemini", cfg) is False
    data = json.loads(tmp_spend.read_text(encoding="utf-8"))
    assert list(data.values())[0] == {"gemini": pytest.approx(price)}


def test_estimate_history_cost_prices_pro_images_from_either_entry(in_memory_db):
    """历史估算跟模型走：经免费档入口出的 Pro 图与付费档入口的同价，一起归到 Pro。"""
    from data import repository

    repository.add_entry("a", "", "/tmp/a.png", "Gemini/gemini-3-pro-image")
    repository.add_entry("b", "", "/tmp/b.png", "Gemini/gemini-3-pro-image")
    repository.add_entry("c", "", "/tmp/c.png", "Gemini/Nano-Banana-Pro")
    repository.add_entry("d", "", "/tmp/d.png", "Gemini/gemini-nano-banana-3")
    est = budget.estimate_history_cost()
    assert est["count"] == 4
    assert est["paid_count"] == 3
    assert est["total"] == pytest.approx(0.45)
    assert est["by_provider"] == {"gemini_nano_banana_pro": {"count": 3, "usd": 0.45}}


def test_router_excludes_overage_when_bucket_exhausted(tmp_spend):
    from services.generation.router import get_provider_order

    cfg = {"sf_key": "sk", "free_overage_daily_budget_usd": 0.01}
    budget.record_spend("siliconflow", cfg)
    order = get_provider_order("a cat", cfg)
    assert "siliconflow" not in order
    assert "pollinations" in order  # 真正免费的接口保留


def test_estimate_history_cost_maps_display_names(in_memory_db):
    """历史花费估算：展示串（manifest 名 + "/模型" 后缀）映射回 stable id 查单价。"""
    from data import repository
    from services.generation import budget

    repository.add_entry("a", "", "/tmp/a.png", "Pollinations/flux")
    repository.add_entry("b", "", "/tmp/b.png", "OpenAI/gpt-image-2.6-flare-standard")
    repository.add_entry("c", "", "/tmp/c.png", "OpenAI/gpt-image-2.6-flare-hd")
    repository.add_entry("d", "", "/tmp/d.png", "未知供应商字符串")
    est = budget.estimate_history_cost()
    assert est["count"] == 4
    assert est["paid_count"] == 2
    assert est["total"] == pytest.approx(0.10)
    assert est["avg"] == pytest.approx(0.05)
    assert est["by_provider"]["openai_image"]["count"] == 2
    # 免费接口不进花费分布
    assert "pollinations" not in est["by_provider"]


def test_resolve_display_prefix_longest_match():
    """最长前缀匹配：Nano-Banana-Pro 不被通用 Gemini 前缀吞掉。"""
    from services.generation import budget

    assert budget.resolve_display_to_id("Gemini/Nano-Banana-Pro") == "gemini_nano_banana_pro"
    assert budget.resolve_display_to_id("Gemini/2.5-flash-image") == "gemini"
    assert budget.resolve_display_to_id("豆包/doubao-seedream-5-5-261028") == "volcengine_ark"
    assert budget.resolve_display_to_id("Pollinations.AI (免费·无需Key)") == "pollinations"  # 旧版遗留名
    assert budget.resolve_display_to_id("完全未知的串") is None
    assert budget.resolve_display_to_id("") is None


def test_retired_provider_history_still_resolves():
    """已退役接口的展示串仍能解析：历史记录里的条目不能变成「未知接口」。"""
    from services.generation import budget

    assert budget.resolve_display_to_id("TogetherAI/FLUX.1-schnell") == "together_ai"
    assert budget.resolve_display_to_id("StabilityAI/core") == "stability_ai"
    assert budget.resolve_display_to_id("💎 Stability AI") == "stability_ai"


def test_retired_paid_provider_keeps_counting_toward_spend(in_memory_db, tmp_spend):
    """退役的付费接口已不在注册表里，但历史记录与当天台账的条目照常按付费计入。

    否则一次升级会让「今日已花」与累计估算凭空变少，预算守卫跟着放松。
    """
    from data import repository
    from services.generation import budget
    from services.providers import ALL_PROVIDERS

    assert "stability_ai" not in ALL_PROVIDERS
    assert not budget.is_paid("stability_ai")
    assert budget.is_billed_as_paid("stability_ai")
    assert not budget.is_billed_as_paid("together_ai")  # 免费档的退役接口不进付费口径

    repository.add_entry("a", "", "/tmp/a.png", "StabilityAI/core")
    repository.add_entry("b", "", "/tmp/b.png", "StabilityAI/ultra")
    est = budget.estimate_history_cost()
    assert est["paid_count"] == 2
    assert est["total"] == pytest.approx(0.08)
    assert est["by_provider"]["stability_ai"] == {"count": 2, "usd": 0.08}

    tmp_spend.write_text(json.dumps({budget._today(): {"stability_ai": 0.04}}), encoding="utf-8")
    assert budget.spent_today({}) == pytest.approx(0.04)
    assert budget.over_budget({"paid_daily_budget_usd": 0.04})


def test_estimate_history_cost_empty(in_memory_db):
    from services.generation import budget

    est = budget.estimate_history_cost()
    assert est["total"] == 0.0
    assert est["paid_count"] == 0
    assert est["avg"] == 0.0
    assert est["by_provider"] == {}


def test_parse_budget_input_accepts_finite_values():
    assert budget.parse_budget_input("5.5") == pytest.approx(5.5)
    assert budget.parse_budget_input("") == 0.0
    assert budget.parse_budget_input("0") == 0.0
    assert budget.parse_budget_input(2) == pytest.approx(2.0)


def test_parse_budget_input_rejects_non_finite_and_negative():
    for raw in ("nan", "inf", "-inf", "-1", "abc", None):
        assert budget.parse_budget_input(raw) is None, raw


def test_parse_budget_input_uses_default_for_init_display():
    assert budget.parse_budget_input("abc", default=2.0) == 2.0
    assert budget.parse_budget_input(float("nan"), default=2.0) == 2.0
    assert budget.parse_budget_input(-3, default=2.0) == 2.0
