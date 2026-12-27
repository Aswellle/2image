"""Nano Banana Pro 一律按付费口径。

免费档 Gemini 的「图像模型」下拉里选了 Pro 之后，这条入口调用的是付费档
同一个按张计费的模型（$0.134/张）。此前只有费用估算跟模型走：自动模式默认
会调用 Pro、只受默认不启用的超额预算约束；显式选别的接口失败后，兜底链还会
把它当免费接口追加进来。现在自动路由、显式选择、队列与 generate_image 都先经
router.dispatch_provider_id 解析，再按付费档入口预占预算、写历史。
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from config.model_catalog import GEMINI_NB_PRO, GEMINI_IMAGE_DEFAULT
from services.application.generation_controller import GenerationController
from services.generation import budget
from services.generation.provider_health import get_health_registry
from services.generation.router import dispatch_provider_id, get_provider_order
from services.image_service import generate_image
from services.providers._net import mark_billed
from services.providers import PROVIDER_NAMES
from ui.queue_panel import _order_for_item, _QueueItem

PRO = "gemini_nano_banana_pro"
PRO_PRICE = budget.PRICING_USD_PER_IMAGE[PRO]
PRO_CFG = {"gemini_key": "sk-fake-key-for-tests-only", "gemini_model": GEMINI_NB_PRO}
NB3_CFG = {"gemini_key": "sk-fake-key-for-tests-only", "gemini_model": GEMINI_IMAGE_DEFAULT}
GEMINI_DISPLAY = PROVIDER_NAMES["gemini"]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(budget, "SPEND_FILE", str(tmp_path / "spend.json"))
    get_health_registry().reset()
    yield
    get_health_registry().reset()


def _fake(display: str, calls: list, outcome=b"png"):
    """记录调用顺序的替身接口；outcome 是异常时抛出。"""

    def fn(prompt, w, h, seed, cfg, log):
        calls.append(display)
        mark_billed()  # 真实接口发出可能计费的请求前都会声明，image_service 据此预占预算
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, display

    return fn


def _generate(cfg, calls, fakes, order):
    with patch("services.image_service.ALL_PROVIDERS", fakes):
        return generate_image("a cat", 64, 64, 1, cfg, provider_order=order)


# ── 解析规则 ──────────────────────────────────────────────────────────


def test_dispatch_provider_id_redirects_only_the_free_entry_on_pro():
    assert dispatch_provider_id("gemini", PRO_CFG) == PRO
    assert dispatch_provider_id("gemini", NB3_CFG) == "gemini"
    assert dispatch_provider_id("gemini", {}) == "gemini"
    assert dispatch_provider_id("gemini", None) == "gemini"
    # 其余接口与空值原样返回
    assert dispatch_provider_id(PRO, PRO_CFG) == PRO
    assert dispatch_provider_id("siliconflow", PRO_CFG) == "siliconflow"
    assert dispatch_provider_id(None, PRO_CFG) is None


# ── 自动路由 ──────────────────────────────────────────────────────────


def test_auto_mode_leaves_pro_out_until_the_user_opts_in():
    order = get_provider_order("", PRO_CFG, fallback_order=["gemini", "siliconflow", "pollinations"])
    assert "gemini" not in order
    assert PRO not in order


def test_auto_mode_resolves_the_free_entry_to_the_paid_entry_once_opted_in():
    cfg = {**PRO_CFG, "paid_auto_opt_in": True, "sf_key": "sk-fake-key-for-tests-only"}
    order = get_provider_order("", cfg, fallback_order=["gemini", "siliconflow", "pollinations"])
    assert "gemini" not in order
    assert order.count(PRO) == 1
    # 排位沿用免费档 Gemini 在原序列里的位置
    assert order.index(PRO) < order.index("siliconflow")


def test_scene_listing_both_entries_yields_the_paid_entry_once():
    cfg = {**PRO_CFG, "openai_key": "k", "recraft_key": "k", "sf_key": "k", "paid_auto_opt_in": True}
    order = get_provider_order("扁平插画 icon 设计", cfg)
    assert order.count(PRO) == 1
    assert "gemini" not in order


def test_img2img_routing_resolves_the_free_entry_the_same_way():
    cfg = {**PRO_CFG, "paid_auto_opt_in": True}
    opted_in = get_provider_order("a cat", cfg, require_img2img=True)
    assert PRO in opted_in
    assert "gemini" not in opted_in
    # 未 opt-in：两条入口都不参与图生图自动路由
    left_out = get_provider_order("a cat", PRO_CFG, require_img2img=True)
    assert PRO not in left_out
    assert "gemini" not in left_out


def test_paid_budget_exhausted_drops_the_redirected_entry():
    cfg = {**PRO_CFG, "paid_auto_opt_in": True, "paid_daily_budget_usd": 0.1}
    budget.record_spend(PRO, cfg)
    assert budget.over_budget(cfg)
    order = get_provider_order("", cfg, fallback_order=["gemini", "pollinations"])
    assert PRO not in order
    assert "gemini" not in order


def test_other_models_keep_the_free_entry_in_auto_mode():
    order = get_provider_order("", NB3_CFG, fallback_order=["gemini", "pollinations"])
    assert "gemini" in order
    assert PRO not in order


# ── 派发：显式顺序 ────────────────────────────────────────────────────


def test_explicit_free_entry_dispatches_the_paid_entry_and_books_the_paid_budget():
    calls = []
    fakes = {
        "gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls),
        PRO: _fake("Gemini/Nano-Banana-Pro", calls),
    }
    cfg = {**PRO_CFG, "paid_daily_budget_usd": 2.0, "free_overage_daily_budget_usd": 5.0}

    _data, used = _generate(cfg, calls, fakes, ["gemini"])

    assert used == "Gemini/Nano-Banana-Pro"
    assert calls == ["Gemini/Nano-Banana-Pro"]
    # 记付费日预算；超额桶启用着也不记
    assert budget.spent_today(cfg) == pytest.approx(PRO_PRICE)
    assert budget.spent_today_overage(cfg) == 0
    ledger = json.loads(open(budget.SPEND_FILE, encoding="utf-8").read())
    assert list(ledger.values()) == [{PRO: pytest.approx(PRO_PRICE)}]


def test_other_models_still_dispatch_the_free_entry():
    calls = []
    fakes = {"gemini": _fake(f"Gemini/{GEMINI_IMAGE_DEFAULT}", calls), PRO: _fake("Gemini/Nano-Banana-Pro", calls)}
    cfg = {**NB3_CFG, "free_overage_daily_budget_usd": 5.0}

    _data, used = _generate(cfg, calls, fakes, ["gemini"])

    assert used == f"Gemini/{GEMINI_IMAGE_DEFAULT}"
    assert calls == [used]
    assert budget.spent_today_overage(cfg) == pytest.approx(budget.OVERAGE_ESTIMATE_USD)
    assert budget.spent_today(cfg) == 0


def test_paid_budget_blocks_the_free_entry_before_any_request_when_pro_is_selected():
    calls = []
    fakes = {"gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls), PRO: _fake("Gemini/Nano-Banana-Pro", calls)}
    cfg = {**PRO_CFG, "paid_daily_budget_usd": 0.1}
    budget.record_spend(PRO, cfg)

    from services.generation.errors import ProviderQuotaError

    with pytest.raises(ProviderQuotaError):
        _generate(cfg, calls, fakes, ["gemini"])
    assert calls == []


def test_overage_guard_does_not_gate_the_free_entry_while_pro_is_selected():
    """选了 Pro 之后不再按超额桶拦：预算检查走付费日预算。"""
    calls = []
    fakes = {"gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls), PRO: _fake("Gemini/Nano-Banana-Pro", calls)}
    cfg = {**PRO_CFG, "free_overage_daily_budget_usd": 0.01}
    budget.record_spend("siliconflow", cfg)

    _data, used = _generate(cfg, calls, fakes, ["gemini"])

    assert used == "Gemini/Nano-Banana-Pro"


# ── 派发：兜底链与默认顺序 ─────────────────────────────────────────────


def test_fallback_chain_does_not_sneak_pro_in_without_opt_in():
    calls = []
    fakes = {
        "siliconflow": _fake("硅基流动/x", calls, ValueError("missing key")),
        "gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls),
        PRO: _fake("Gemini/Nano-Banana-Pro", calls),
        "pollinations": _fake("Pollinations/flux", calls),
    }

    _data, used = _generate(PRO_CFG, calls, fakes, ["siliconflow"])

    assert used == "Pollinations/flux"
    assert calls == ["硅基流动/x", "Pollinations/flux"]


def test_fallback_chain_may_use_pro_once_opted_in():
    calls = []
    fakes = {
        "siliconflow": _fake("硅基流动/x", calls, ValueError("missing key")),
        "gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls),
        PRO: _fake("Gemini/Nano-Banana-Pro", calls),
        "pollinations": _fake("Pollinations/flux", calls),
    }
    cfg = {**PRO_CFG, "paid_auto_opt_in": True, "paid_daily_budget_usd": 2.0}

    _data, used = _generate(cfg, calls, fakes, ["siliconflow"])

    assert used == "Gemini/Nano-Banana-Pro"
    assert calls == ["硅基流动/x", "Gemini/Nano-Banana-Pro"]
    assert budget.spent_today(cfg) == pytest.approx(PRO_PRICE)


def test_fallback_chain_respects_the_paid_budget_for_the_redirected_entry():
    calls = []
    fakes = {
        "siliconflow": _fake("硅基流动/x", calls, ValueError("missing key")),
        "gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls),
        PRO: _fake("Gemini/Nano-Banana-Pro", calls),
        "pollinations": _fake("Pollinations/flux", calls),
    }
    cfg = {**PRO_CFG, "paid_auto_opt_in": True, "paid_daily_budget_usd": 0.1}
    budget.record_spend(PRO, cfg)

    _data, _used = _generate(cfg, calls, fakes, ["siliconflow"])

    assert calls == ["硅基流动/x", "Pollinations/flux"]


def test_default_free_chain_keeps_pro_out_unless_opted_in():
    calls = []
    fakes = {"gemini": _fake(f"Gemini/{GEMINI_NB_PRO}", calls), PRO: _fake("Gemini/Nano-Banana-Pro", calls)}

    with pytest.raises(RuntimeError):
        _generate(PRO_CFG, calls, fakes, None)
    assert calls == []

    _data, used = _generate({**PRO_CFG, "paid_auto_opt_in": True}, calls, fakes, None)
    assert used == "Gemini/Nano-Banana-Pro"


# ── 显式选择：单图、变体与队列 ────────────────────────────────────────


def _controller(cfg):
    app = MagicMock()
    app.cfg = cfg
    app.content._batch_panel._running = False
    app.content.pt.get.return_value = "a cat"
    app.content.pv.get.return_value = GEMINI_DISPLAY
    app.content.szv.get.return_value = "1024x1024"
    return GenerationController(app), app


def test_single_image_selection_dispatches_the_paid_entry_for_pro():
    controller, app = _controller(PRO_CFG)
    controller._precheck_provider = MagicMock(return_value=True)

    with patch("services.application.generation_controller.threading.Thread") as thread:
        controller.generate()

    thread.assert_called_once()
    assert app._batch_params["porder"] == [PRO]


def test_variant_selection_dispatches_the_paid_entry_for_pro():
    controller, app = _controller(PRO_CFG)
    app.content.variant_n_var.get.return_value = 4
    controller._precheck_provider = MagicMock(return_value=True)

    controller.generate_variants()

    assert app._batch_params["porder"] == [PRO]
    app.content._batch_panel.start_batch.assert_called_once()


def test_selection_keeps_the_free_entry_for_other_models():
    controller, app = _controller(NB3_CFG)
    controller._precheck_provider = MagicMock(return_value=True)

    with patch("services.application.generation_controller.threading.Thread"):
        controller.generate()

    assert app._batch_params["porder"] == ["gemini"]


def test_precheck_blocks_pro_on_an_exhausted_paid_budget():
    cfg = {**PRO_CFG, "paid_daily_budget_usd": 0.1}
    budget.record_spend(PRO, cfg)
    controller, _app = _controller(cfg)

    with patch("services.application.generation_controller.messagebox") as box:
        assert controller._precheck_provider(GEMINI_DISPLAY) is False

    from config.i18n import _

    assert box.showwarning.call_args.args[0] == _("dlg_budget_exhausted_title")


def test_precheck_does_not_gate_other_models_on_the_paid_budget():
    cfg = {**NB3_CFG, "paid_daily_budget_usd": 0.1}
    budget.record_spend(PRO, cfg)
    controller, _app = _controller(cfg)

    with patch("services.application.generation_controller.messagebox") as box:
        assert controller._precheck_provider(GEMINI_DISPLAY) is True

    box.showwarning.assert_not_called()


def test_queue_runs_the_free_entry_as_the_paid_entry_for_pro():
    item = _QueueItem("a cat", "1024x1024", ["gemini"])

    assert _order_for_item(item, PRO_CFG) == [PRO]
    assert _order_for_item(item, NB3_CFG) == ["gemini"]


def test_queue_auto_items_route_through_the_same_rule():
    item = _QueueItem("a cat", "1024x1024", None)

    assert PRO not in _order_for_item(item, PRO_CFG)
    assert PRO in _order_for_item(item, {**PRO_CFG, "paid_auto_opt_in": True})
