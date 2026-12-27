"""tests/test_wizard_model_choice.py — 配置向导的模型下拉。

· 手改 config.json 接入的目录外模型 ID（官方新快照等）在打开向导再保存后
  必须原样保留——_model_choices 的文档承诺对所有模型族成立，而不只对
  用了它的那两个下拉成立
· 下拉选项必须逐项来自模型目录（顺序一致），不允许另抄一份清单
· 通义万相族在目录里有可选值，向导必须提供下拉（此前只能手改配置）
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest

from config.model_catalog import (
    ARK_IMAGE_DEFAULT,
    ARK_IMAGE_MODELS,
    ARK_IMAGE_NAMES,
    BFL_IMAGE_NAMES,
    BFL_TXT2IMG_DEFAULT,
    BFL_TXT2IMG_MODELS,
    DASHSCOPE_DEFAULT,
    DASHSCOPE_MODELS,
    DASHSCOPE_NAMES,
    FAL_IMAGE_DEFAULT,
    FAL_IMAGE_MODELS,
    FAL_IMAGE_NAMES,
    GEMINI_IMAGE_DEFAULT,
    GEMINI_IMAGE_MODELS,
    GEMINI_IMAGE_NAMES,
    GPT_IMAGE_DEFAULT,
    GPT_IMAGE_MODELS,
    GPT_IMAGE_NAMES,
    MINIMAX_IMAGE_DEFAULT,
    MINIMAX_IMAGE_MODELS,
    MINIMAX_IMAGE_NAMES,
    RECRAFT_DEFAULT,
    RECRAFT_IMAGE_NAMES,
    RECRAFT_MODELS,
    XAI_IMAGE_DEFAULT,
    XAI_IMAGE_MODELS,
    XAI_IMAGE_NAMES,
)
from config.i18n import _
from config.settings import DEFAULT_CONFIG
from services.providers.replicate_flux import MODEL_DEFAULT as REPLICATE_MODEL_DEFAULT
from services.providers.replicate_flux import MODEL_ORDER as REPLICATE_MODEL_ORDER
from services.providers.replicate_flux import REPLICATE_IMAGE_NAMES

# (cfg 键, 目录默认值, 目录清单, 人类可读名, 向导里的 StringVar 属性名)
PAID_FAMILIES = [
    ("gpt_image_model", GPT_IMAGE_DEFAULT, GPT_IMAGE_MODELS, GPT_IMAGE_NAMES, "gpt_image_model_var"),
    ("replicate_model", REPLICATE_MODEL_DEFAULT, REPLICATE_MODEL_ORDER, REPLICATE_IMAGE_NAMES, "repl_model_var"),
    ("ark_model", ARK_IMAGE_DEFAULT, ARK_IMAGE_MODELS, ARK_IMAGE_NAMES, "ark_model_var"),
    ("bfl_model", BFL_TXT2IMG_DEFAULT, BFL_TXT2IMG_MODELS, BFL_IMAGE_NAMES, "bfl_model_var"),
    ("fal_model", FAL_IMAGE_DEFAULT, FAL_IMAGE_MODELS, FAL_IMAGE_NAMES, "fal_model_var"),
    ("xai_model", XAI_IMAGE_DEFAULT, XAI_IMAGE_MODELS, XAI_IMAGE_NAMES, "xai_model_var"),
    ("recraft_model", RECRAFT_DEFAULT, RECRAFT_MODELS, RECRAFT_IMAGE_NAMES, "recraft_model_var"),
    ("minimax_model", MINIMAX_IMAGE_DEFAULT, MINIMAX_IMAGE_MODELS, MINIMAX_IMAGE_NAMES, "mm_model_var"),
]
FREE_FAMILIES = [
    ("gemini_model", GEMINI_IMAGE_DEFAULT, GEMINI_IMAGE_MODELS, GEMINI_IMAGE_NAMES, "gm_model_var"),
    ("dashscope_model", DASHSCOPE_DEFAULT, DASHSCOPE_MODELS, DASHSCOPE_NAMES, "ds_model_var"),
]

CUSTOM_ID = "vendor/future-snapshot-9"


def _combobox_for(widget, var):
    for child in widget.winfo_children():
        if isinstance(child, ttk.Combobox) and str(child.cget("textvariable")) == var._name:
            return child
        hit = _combobox_for(child, var)
        if hit is not None:
            return hit
    return None


def _open_paid(app_obj, cfg):
    from ui.wizard_paid import PaidWizard

    saved: dict = {}
    win = PaidWizard(app_obj.root, cfg, lambda new_cfg: saved.update(new_cfg))
    return win, saved


def _open_free(app_obj, cfg):
    from ui.wizard_free import ConfigWizard

    saved: dict = {}
    win = ConfigWizard(app_obj.root, cfg, lambda new_cfg: saved.update(new_cfg))
    return win, saved


@pytest.fixture(autouse=True)
def _no_disk_write(monkeypatch):
    monkeypatch.setattr("config.settings.save_config", lambda _cfg: None)


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


# ── 目录外自定义 ID ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("cfg_key", "default", "models", "names", "var_name"),
    PAID_FAMILIES,
    ids=[case[0] for case in PAID_FAMILIES],
)
def test_paid_wizard_keeps_custom_model_id(app, monkeypatch, cfg_key, default, models, names, var_name):
    from ui import wizard_paid

    monkeypatch.setattr(wizard_paid.messagebox, "askyesno", lambda *a, **k: True)
    real, _cfg_backup = app
    cfg = dict(DEFAULT_CONFIG)
    cfg[cfg_key] = CUSTOM_ID

    win, saved = _open_paid(real, cfg)
    try:
        shown = getattr(win, var_name).get()
        win._save()
    finally:
        _destroy(win)

    assert shown == CUSTOM_ID, "下拉应显示用户手填的 ID，而不是悄悄换成默认项"
    assert saved[cfg_key] == CUSTOM_ID, "只是打开向导再保存，手填的模型 ID 就被改回默认"


@pytest.mark.parametrize(
    ("cfg_key", "default", "models", "names", "var_name"),
    FREE_FAMILIES,
    ids=[case[0] for case in FREE_FAMILIES],
)
def test_free_wizard_keeps_custom_model_id(app, cfg_key, default, models, names, var_name):
    real, _cfg_backup = app
    cfg = dict(DEFAULT_CONFIG)
    cfg[cfg_key] = CUSTOM_ID

    win, saved = _open_free(real, cfg)
    try:
        assert hasattr(win, var_name), f"向导缺少 {cfg_key} 的下拉"
        shown = getattr(win, var_name).get()
        win._save()
    finally:
        _destroy(win)

    assert shown == CUSTOM_ID
    assert saved[cfg_key] == CUSTOM_ID


# ── 目录内模型：显示名与 ID 的往返 ──────────────────────────────


@pytest.mark.parametrize(
    ("cfg_key", "default", "models", "names", "var_name"),
    PAID_FAMILIES,
    ids=[case[0] for case in PAID_FAMILIES],
)
def test_paid_wizard_shows_and_saves_catalog_models(app, monkeypatch, cfg_key, default, models, names, var_name):
    from ui import wizard_paid

    monkeypatch.setattr(wizard_paid.messagebox, "askyesno", lambda *a, **k: True)
    other = next(m for m in models if m != default)
    cfg = dict(DEFAULT_CONFIG)
    cfg[cfg_key] = other

    real, _cfg_backup = app
    win, saved = _open_paid(real, cfg)
    try:
        assert getattr(win, var_name).get() == names[other]
        win._save()
    finally:
        _destroy(win)

    assert saved[cfg_key] == other


@pytest.mark.parametrize(
    ("cfg_key", "default", "models", "names", "var_name"),
    FREE_FAMILIES,
    ids=[case[0] for case in FREE_FAMILIES],
)
def test_free_wizard_shows_and_saves_catalog_models(app, cfg_key, default, models, names, var_name):
    other = next(m for m in models if m != default)
    cfg = dict(DEFAULT_CONFIG)
    cfg[cfg_key] = other

    real, _cfg_backup = app
    win, saved = _open_free(real, cfg)
    try:
        assert getattr(win, var_name).get() == names[other]
        win._save()
    finally:
        _destroy(win)

    assert saved[cfg_key] == other


# ── 下拉选项来自目录 ────────────────────────────────────────────


def test_paid_wizard_options_come_from_the_catalog(app, monkeypatch):
    from ui import wizard_paid

    monkeypatch.setattr(wizard_paid.messagebox, "askyesno", lambda *a, **k: True)
    real, _cfg_backup = app
    win, _saved = _open_paid(real, dict(DEFAULT_CONFIG))
    try:
        for cfg_key, default, models, names, var_name in PAID_FAMILIES:
            box = _combobox_for(win, getattr(win, var_name))
            assert box is not None, f"{cfg_key} 没有下拉"
            # 选项逐项来自目录；族内默认型号带本地化的「推荐」标记
            assert list(box.cget("values")) == [
                names[m] + (_("model_recommended_marker") if m == default else "") for m in models
            ], cfg_key
    finally:
        _destroy(win)


def test_free_wizard_options_come_from_the_catalog(app):
    real, _cfg_backup = app
    win, _saved = _open_free(real, dict(DEFAULT_CONFIG))
    try:
        for cfg_key, default, models, names, var_name in FREE_FAMILIES:
            box = _combobox_for(win, getattr(win, var_name))
            assert box is not None, f"{cfg_key} 没有下拉"
            # 选项逐项来自目录；族内默认型号带本地化的「推荐」标记
            assert list(box.cget("values")) == [
                names[m] + (_("model_recommended_marker") if m == default else "") for m in models
            ], cfg_key
    finally:
        _destroy(win)


# ── 通义万相：向导介绍的就是目录默认模型 ────────────────────────


def _labels(widget):
    for child in widget.winfo_children():
        if isinstance(child, tk.Label):
            yield child
        yield from _labels(child)


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
def test_dashscope_intro_names_the_catalog_default(app, lang):
    """介绍文案曾写死旧默认模型（wan2.5），而代码默认值早已是 wan2.6。"""
    from config.i18n import set_language
    from ui.wizard_free import ConfigWizard

    set_language(lang)
    real, _cfg_backup = app
    win = ConfigWizard(real.root, dict(DEFAULT_CONFIG), lambda _cfg: None)
    try:
        texts = [str(lbl.cget("text")) for lbl in _labels(win)]
    finally:
        _destroy(win)
        set_language("zh-CN")

    assert any(t.startswith("•") and DASHSCOPE_DEFAULT in t for t in texts), (
        f"{lang}: 通义万相的介绍里没有出现目录默认模型 {DASHSCOPE_DEFAULT}"
    )
    stale = ("wan2.5-t2i 模型（现役默认）", "wan2.5-t2i model (current default)")
    assert not any(any(old in t for old in stale) for t in texts)
