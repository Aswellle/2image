"""预算在发请求之前就预占：并发、失败与重试都记在账上。

此前预算只在任务开始时检查一次、成功之后才记账：
  · 六个变体格子几乎同时发出，全部赶在第一笔记账之前通过了检查
  · 请求已经发出、可能已被受理并计费，只要最后没拿到图就不记账
"""

from __future__ import annotations

import importlib
import threading
from unittest.mock import MagicMock, patch

import pytest
import requests

from services.generation import budget
from services.generation.errors import (
    ProviderAuthError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderQuotaError,
    ProviderRateLimitError,
)
from services.image_service import _wrap_provider_fn
from services.providers._net import mark_billed, reset_billed

# 每次请求估算 0.05
UNIT = 0.05


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(budget, "SPEND_FILE", str(tmp_path / "spend.json"))
    return tmp_path / "spend.json"


def _ledger_total() -> float:
    return round(sum(sum(day.values()) for day in budget.load_spend().values()), 6)


def _billing_provider(outcome):
    """先声明计费、再给出结果的替身接口（真实接口在提交前都会这样做）。"""

    def fn(prompt, w, h, seed, cfg, log):
        mark_billed()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, "P/model"

    return fn


def _call(fn, provider_id, cfg):
    return _wrap_provider_fn(fn, provider_id)("a cat", 64, 64, 1, cfg, lambda _msg: None)


def test_six_cells_cannot_all_pass_a_budget_that_covers_three(ledger):
    cfg = {"paid_daily_budget_usd": 3 * UNIT}
    sent, refused = [], []
    start = threading.Barrier(6)

    def run():
        wrapped = _wrap_provider_fn(_billing_provider(b"png"), "openai_image")
        start.wait()
        try:
            wrapped("a cat", 64, 64, 1, dict(cfg), lambda _msg: None)
            sent.append(1)
        except ProviderQuotaError:
            refused.append(1)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)

    assert len(sent) == 3, f"预算只够三张，却发出了 {len(sent)} 个请求"
    assert len(refused) == 3
    assert _ledger_total() == pytest.approx(3 * UNIT)


def test_a_request_that_may_have_been_billed_is_recorded_even_when_it_fails(ledger):
    """提交后超时：这一笔可能已经被受理并计费，必须记账。"""
    cfg = {"paid_daily_budget_usd": 5.0}

    with pytest.raises(ProviderError):
        _call(_billing_provider(requests.exceptions.ReadTimeout("slow")), "openai_image", cfg)

    assert _ledger_total() == pytest.approx(UNIT)


@pytest.mark.parametrize(
    "rejection",
    [ProviderAuthError("bad key"), ProviderQuotaError("no funds"), ProviderInvalidRequestError("bad params")],
    ids=["401", "402", "400"],
)
def test_a_request_the_server_refused_gives_its_reservation_back(ledger, rejection):
    cfg = {"paid_daily_budget_usd": 5.0}

    with pytest.raises(ProviderError):
        _call(_billing_provider(rejection), "openai_image", cfg)

    assert _ledger_total() == 0


def test_a_rate_limited_request_gives_its_reservation_back(ledger):
    """429：接口在拒收时清除计费声明，预占随之归还。"""

    def fn(prompt, w, h, seed, cfg, log):
        mark_billed()
        reset_billed()  # 429 分支
        raise ProviderRateLimitError("slow down")

    with pytest.raises(ProviderRateLimitError):
        _call(fn, "openai_image", {"paid_daily_budget_usd": 5.0})

    assert _ledger_total() == 0


def test_every_billable_request_inside_one_attempt_is_reserved(ledger):
    """一次尝试里连发几笔（例如换模型重提）：每发一笔都要过一次预算。"""
    cfg = {"paid_daily_budget_usd": 2 * UNIT}

    def fn(prompt, w, h, seed, cfg, log):
        for _ in range(3):
            mark_billed()
        return b"png", "P/model"

    with pytest.raises(ProviderQuotaError):
        _call(fn, "openai_image", cfg)

    assert _ledger_total() == pytest.approx(2 * UNIT), "第三笔被拦下，前两笔照常记账"


def test_success_is_recorded_exactly_once(ledger):
    cfg = {"paid_daily_budget_usd": 5.0}

    data, _used = _call(_billing_provider(b"png"), "openai_image", cfg)

    assert data == b"png"
    assert _ledger_total() == pytest.approx(UNIT), "成功路径重复记了一次"


def test_a_budget_smaller_than_one_image_still_allows_the_first(ledger):
    cfg = {"paid_daily_budget_usd": 0.01}

    _call(_billing_provider(b"png"), "openai_image", cfg)
    with pytest.raises(ProviderQuotaError):
        _call(_billing_provider(b"png"), "openai_image", cfg)

    assert _ledger_total() == pytest.approx(UNIT)


def test_an_unlimited_budget_records_without_blocking(ledger):
    cfg = {"paid_daily_budget_usd": 0}  # 0 = 不限

    for _ in range(5):
        _call(_billing_provider(b"png"), "openai_image", cfg)

    assert _ledger_total() == pytest.approx(5 * UNIT)


def test_overage_bucket_reserves_the_same_way(ledger):
    cfg = {"free_overage_daily_budget_usd": 0.08}

    _call(_billing_provider(b"png"), "siliconflow", cfg)
    with pytest.raises(ProviderQuotaError):
        _call(_billing_provider(b"png"), "siliconflow", cfg)

    assert _ledger_total() == pytest.approx(UNIT)


def test_overage_bucket_disabled_leaves_no_trace(ledger):
    """超额预算没启用（默认）：免费档接口照旧不写台账。"""

    _call(_billing_provider(b"png"), "siliconflow", {})

    assert not ledger.exists()


def test_free_provider_never_touches_the_ledger(ledger):
    _call(_billing_provider(b"png"), "pollinations", {"paid_daily_budget_usd": 0.01})

    assert not ledger.exists()


BILLABLE_PROVIDERS = [
    *(
        (module, fn, {key: "x-test"})
        for module, fn, key in [
            ("siliconflow", "try_siliconflow", "sf_key"),
            ("gemini", "try_gemini", "gemini_key"),
            ("openrouter", "try_openrouter", "openrouter_key"),
            ("segmind", "try_segmind", "segmind_key"),
            ("modelslab", "try_modelslab", "modelslab_key"),
            ("together_ai", "try_together_ai", "together_key"),
            ("dashscope_qwen", "try_dashscope_qwen", "dashscope_key"),
            ("bria_ai", "try_bria_ai", "bria_key"),
            ("openai_image", "try_openai_image", "openai_key"),
            ("stability_ai", "try_stability_ai", "stability_key"),
            ("replicate_flux", "try_replicate", "replicate_key"),
            ("xai_grok", "try_xai_grok", "xai_key"),
            ("ideogram", "try_ideogram", "ideogram_key"),
            ("fal_flux", "try_fal_flux", "fal_key"),
            ("recraft", "try_recraft", "recraft_key"),
            ("minimax_image", "try_minimax_image", "minimax_key"),
            ("volcengine_ark", "try_volcengine_ark", "volcengine_key"),
            ("bfl_flux", "try_bfl_flux", "bfl_key"),
            ("gemini_nano_banana_pro", "try_gemini_nano_banana_pro", "gemini_key"),
        ]
    ),
]


@pytest.mark.parametrize(("module_name", "fn_name", "keys"), BILLABLE_PROVIDERS)
def test_every_provider_that_can_bill_reserves_before_its_request(ledger, module_name, fn_name, keys):
    """任何可能计费的接口，请求一发出去就必须已经在账上占了一格。"""
    mod = importlib.import_module(f"services.providers.{module_name}")
    sess = MagicMock()
    sess.post.side_effect = requests.exceptions.ReadTimeout("read timed out")
    cfg = {**keys, "paid_auto_opt_in": True, "paid_daily_budget_usd": 50.0, "free_overage_daily_budget_usd": 50.0}

    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderError):
            _wrap_provider_fn(getattr(mod, fn_name))(  # 不传接口 ID：按注册表反查
                "a cat", 512, 512, 1, cfg, lambda _msg: None
            )

    provider_id = module_name
    assert sess.post.call_count >= 1
    assert _ledger_total() == pytest.approx(budget.estimate_cost(provider_id)), (
        f"{provider_id} 的请求发出前没有预占预算"
    )


def test_bria_and_dashscope_count_toward_the_overage_budget():
    """两者的免费额度用完后都按量计费，超额桶启用时要记进去。"""

    assert {"bria_ai", "dashscope_qwen"} <= budget.OVERAGE_PROVIDERS


def test_generate_image_records_one_unit_per_success(ledger, monkeypatch):
    from services import image_service

    monkeypatch.setattr(image_service, "ALL_PROVIDERS", {"openai_image": _billing_provider(b"png")})
    monkeypatch.setattr(image_service, "DEFAULT_ORDER", ["openai_image"])
    monkeypatch.setattr("services.providers.FREE_PROVIDERS", set())
    monkeypatch.setattr("services.providers.PROVIDER_KEYS", {"openai_image": "openai_key"})
    cfg = {"openai_key": "sk-test", "paid_auto_opt_in": True, "paid_daily_budget_usd": 5.0}

    data, _shown = image_service.generate_image("a cat", 64, 64, 1, cfg, provider_order=["openai_image"])

    assert data == b"png"
    assert _ledger_total() == pytest.approx(UNIT)


@pytest.mark.parametrize(("module_name", "fn_name", "keys"), BILLABLE_PROVIDERS)
def test_an_exhausted_budget_stops_every_billable_provider_before_it_sends(ledger, module_name, fn_name, keys):
    """预算已用完：任何可能计费的接口都必须在发出请求之前被拦下。

    计费声明出现在各接口提交代码的正前方，拦下的异常不能被外层的
    重试 / 换模型逻辑吞掉，否则会绕过预算继续发请求。
    """
    mod = importlib.import_module(f"services.providers.{module_name}")
    provider_id = module_name
    # 预算只够一张，而今天已经用过一张：再来任何一笔都该被拦下
    cfg = {**keys, "paid_auto_opt_in": True, "paid_daily_budget_usd": 0.06, "free_overage_daily_budget_usd": 0.06}
    budget.record_spend(provider_id, cfg)
    sess = MagicMock()

    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderQuotaError):
            _wrap_provider_fn(getattr(mod, fn_name))("a cat", 512, 512, 1, cfg, lambda _msg: None)

    assert sess.post.call_count == 0, f"{provider_id} 在预算用完之后仍然发出了请求"
