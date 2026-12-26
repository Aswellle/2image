"""付费向导的下拉：画质 / 档位显示可读文案并保存内部取值；Recraft 风格只对 V3 可用。

此前画质与档位下拉直接列出内部取值（xhigh、very_low、sd3.5-large），旁边再
放一行「core= fastest」式的对照提示；Recraft 的风格下拉在所有模型下都能调，
而只有 V3 会读它。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest

from config.i18n import set_language
from config.model_catalog import RECRAFT_DEFAULT, RECRAFT_IMAGE_NAMES, RECRAFT_V3
from config.settings import DEFAULT_CONFIG
from services.providers.ideogram import IDEOGRAM_QUALITIES
from services.providers.openai_image import GPT_IMAGE_QUALITIES
from services.providers.stability_ai import _EP as STABILITY_ENDPOINTS

# (配置键, 向导里的 StringVar 属性名, 内部取值, 默认值, 文案映射的种类)
CHOICE_ROWS = [
    ("gpt_image_quality", "gpt_image_quality_var", GPT_IMAGE_QUALITIES, "auto", "quality"),
    ("ideogram_quality", "ideo_quality_var", IDEOGRAM_QUALITIES, "medium", "quality"),
    ("stability_model", "stab_model_var", tuple(STABILITY_ENDPOINTS), "core", "tier"),
]


def _combobox_for(widget, var):
    for child in widget.winfo_children():
        if isinstance(child, ttk.Combobox) and str(child.cget("textvariable")) == var._name:
            return child
        hit = _combobox_for(child, var)
        if hit is not None:
            return hit
    return None


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


def _open_paid(app_obj, cfg, monkeypatch):
    from ui import wizard_paid
    from ui.wizard_paid import PaidWizard

    monkeypatch.setattr(wizard_paid.messagebox, "askyesno", lambda *a, **k: True)
    saved: dict = {}
    win = PaidWizard(app_obj.root, cfg, lambda new_cfg: saved.update(new_cfg))
    return win, saved


def _names(kind: str) -> dict[str, str]:
    from ui import wizard_paid

    return wizard_paid._quality_names() if kind == "quality" else wizard_paid._stability_tier_names()


@pytest.fixture(autouse=True)
def _no_disk_write(monkeypatch):
    monkeypatch.setattr("config.settings.save_config", lambda _cfg: None)


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
@pytest.mark.parametrize("cfg_key", ["gpt_image_quality", "ideogram_quality", "stability_model"])
def test_choice_dropdowns_show_readable_labels(app, monkeypatch, lang, cfg_key):
    """下拉列出的是译文而不是内部取值，顺序与 provider 接受的枚举一致。"""
    _key, var_name, tokens, default, kind = next(row for row in CHOICE_ROWS if row[0] == cfg_key)
    set_language(lang)
    try:
        real, _cfg_backup = app
        win, _saved = _open_paid(real, dict(DEFAULT_CONFIG), monkeypatch)
        try:
            box = _combobox_for(win, getattr(win, var_name))
            names = _names(kind)
            assert list(box.cget("values")) == [names[token] for token in tokens]
            assert getattr(win, var_name).get() == names[default]
            # 没有哪个档位漏掉文案、原样露出内部取值
            assert not set(names.values()) & set(tokens)
        finally:
            _destroy(win)
    finally:
        set_language("zh-CN")


@pytest.mark.parametrize("cfg_key", ["gpt_image_quality", "ideogram_quality", "stability_model"])
def test_choice_dropdowns_save_the_internal_value(app, monkeypatch, cfg_key):
    """选中的是译文，写回配置的必须是对应的内部取值。"""
    _key, var_name, tokens, _default, kind = next(row for row in CHOICE_ROWS if row[0] == cfg_key)
    real, _cfg_backup = app
    win, saved = _open_paid(real, dict(DEFAULT_CONFIG), monkeypatch)
    try:
        getattr(win, var_name).set(_names(kind)[tokens[-1]])
        win._save()
    finally:
        _destroy(win)
    assert saved[cfg_key] == tokens[-1]


@pytest.mark.parametrize(("cfg_key", "custom"), [("gpt_image_quality", "hd"), ("ideogram_quality", "turbo")])
def test_choice_dropdowns_keep_a_hand_edited_value(app, monkeypatch, cfg_key, custom):
    """手改配置里的目录外取值照旧显示、照旧写回，不被悄悄换成默认档。"""
    _key, var_name, _tokens, _default, _kind = next(row for row in CHOICE_ROWS if row[0] == cfg_key)
    real, _cfg_backup = app
    win, saved = _open_paid(real, dict(DEFAULT_CONFIG, **{cfg_key: custom}), monkeypatch)
    try:
        box = _combobox_for(win, getattr(win, var_name))
        assert list(box.cget("values"))[0] == custom
        assert getattr(win, var_name).get() == custom
        win._save()
    finally:
        _destroy(win)
    assert saved[cfg_key] == custom


def test_stability_tiers_match_the_provider_endpoints():
    """向导列出的档位必须都是 provider 认识的端点。"""
    from ui.wizard_paid import STABILITY_TIERS

    assert STABILITY_TIERS == tuple(STABILITY_ENDPOINTS)


def test_recraft_style_dropdown_only_enables_for_v3(app, monkeypatch):
    """风格只对 Recraft V3 生效：其余模型下禁用，切回 V3 时恢复可用。"""
    real, _cfg_backup = app
    win, saved = _open_paid(real, dict(DEFAULT_CONFIG), monkeypatch)
    try:
        box = win.recraft_style_box
        assert win.recraft_model_var.get() == RECRAFT_IMAGE_NAMES[RECRAFT_DEFAULT]
        assert str(box.cget("state")) == "disabled"
        win.recraft_model_var.set(RECRAFT_IMAGE_NAMES[RECRAFT_V3])
        assert str(box.cget("state")) == "readonly"
        win.recraft_model_var.set(RECRAFT_IMAGE_NAMES[RECRAFT_DEFAULT])
        assert str(box.cget("state")) == "disabled"
        win._save()
    finally:
        _destroy(win)
    # 禁用不妨碍保存：选中的风格留着，切回 V3 时还在
    assert saved["recraft_style"] == "realistic_image"


def test_recraft_style_dropdown_starts_enabled_when_v3_is_selected(app, monkeypatch):
    real, _cfg_backup = app
    win, _saved = _open_paid(real, dict(DEFAULT_CONFIG, recraft_model=RECRAFT_V3), monkeypatch)
    try:
        assert str(win.recraft_style_box.cget("state")) == "readonly"
    finally:
        _destroy(win)


def test_widen_popdown_fits_the_longest_entry(tk_root):
    """弹出列表的列宽跟随最长条目（CJK 按两列计），而不是 Tk 固定的 20 列。"""
    from ui.components.dropdown import widen_popdown

    box = ttk.Combobox(tk_root, values=["short", "这是一个明显更长的下拉条目"], width=10)
    widen_popdown(box)
    try:
        width = box.tk.call(f"{box}.popdown.f.l", "configure", "-width")[-1]
        assert int(width) == 13 * 2 + 2, width  # 13 个汉字 × 2 列 + 余量；Tk 默认只有 20 列
    finally:
        box.destroy()
