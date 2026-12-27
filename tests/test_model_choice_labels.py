"""模型下拉的显示名：中性的官方名称 + 本地化的「推荐」标记。

此前目录名写死中文括注（「Nano Banana 3 (推荐)」「豆包 Seedream 5.5 (推荐)」），
英文界面原样露出中文；provider 又把这些名字写进历史记录与日志，所以目录名不能
按语言取值。现在目录只放中性名，默认型号的标记由 ui/model_choice.py 在下拉里
按语言追加，写回配置时再去掉。
"""

from __future__ import annotations

import importlib
import re

import pytest
from tkinter import ttk

import config.model_catalog as catalog
from config.i18n import STRINGS, set_language
from config.settings import DEFAULT_CONFIG
from services.providers.replicate_flux import MODEL_DEFAULT as REPLICATE_MODEL_DEFAULT
from services.providers.replicate_flux import REPLICATE_IMAGE_NAMES
from ui.model_choice import MARKER_KEY, model_choices, model_id_from_display

# 目录里的 9 张名称表 + Replicate 自有的 1 张
NAME_TABLES = {
    name: table for name, table in vars(catalog).items() if name.endswith("_NAMES") and isinstance(table, dict)
} | {"REPLICATE_IMAGE_NAMES": REPLICATE_IMAGE_NAMES}

# (向导模块, 向导类, 配置键, StringVar 属性名, 族内默认 ID, 名称表)
MODEL_ROWS = [
    (
        "ui.wizard_paid",
        "PaidWizard",
        "gpt_image_model",
        "gpt_image_model_var",
        catalog.GPT_IMAGE_DEFAULT,
        catalog.GPT_IMAGE_NAMES,
    ),
    (
        "ui.wizard_paid",
        "PaidWizard",
        "replicate_model",
        "repl_model_var",
        REPLICATE_MODEL_DEFAULT,
        REPLICATE_IMAGE_NAMES,
    ),
    ("ui.wizard_paid", "PaidWizard", "ark_model", "ark_model_var", catalog.ARK_IMAGE_DEFAULT, catalog.ARK_IMAGE_NAMES),
    (
        "ui.wizard_paid",
        "PaidWizard",
        "bfl_model",
        "bfl_model_var",
        catalog.BFL_TXT2IMG_DEFAULT,
        catalog.BFL_IMAGE_NAMES,
    ),
    ("ui.wizard_paid", "PaidWizard", "xai_model", "xai_model_var", catalog.XAI_IMAGE_DEFAULT, catalog.XAI_IMAGE_NAMES),
    ("ui.wizard_paid", "PaidWizard", "fal_model", "fal_model_var", catalog.FAL_IMAGE_DEFAULT, catalog.FAL_IMAGE_NAMES),
    (
        "ui.wizard_paid",
        "PaidWizard",
        "recraft_model",
        "recraft_model_var",
        catalog.RECRAFT_DEFAULT,
        catalog.RECRAFT_IMAGE_NAMES,
    ),
    (
        "ui.wizard_paid",
        "PaidWizard",
        "minimax_model",
        "mm_model_var",
        catalog.MINIMAX_IMAGE_DEFAULT,
        catalog.MINIMAX_IMAGE_NAMES,
    ),
    (
        "ui.wizard_free",
        "ConfigWizard",
        "gemini_model",
        "gm_model_var",
        catalog.GEMINI_IMAGE_DEFAULT,
        catalog.GEMINI_IMAGE_NAMES,
    ),
    (
        "ui.wizard_free",
        "ConfigWizard",
        "dashscope_model",
        "ds_model_var",
        catalog.DASHSCOPE_DEFAULT,
        catalog.DASHSCOPE_NAMES,
    ),
]

_NON_NEUTRAL = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\uff08\uff09()]")


@pytest.fixture(autouse=True)
def _no_disk_write(monkeypatch):
    monkeypatch.setattr("config.settings.save_config", lambda _cfg: None)


@pytest.fixture(autouse=True)
def _restore_language():
    yield
    set_language("zh-CN")


# ── 目录名：中性 ──────────────────────────────────────────────────────


def test_every_name_table_is_language_neutral():
    """名称表里没有中文、没有括注：英文界面不再露出中文，历史记录与日志里也只有官方名。"""
    assert len(NAME_TABLES) == 10, sorted(NAME_TABLES)
    offenders = {
        f"{table}[{model}]": name
        for table, names in NAME_TABLES.items()
        for model, name in names.items()
        if _NON_NEUTRAL.search(name)
    }
    assert offenders == {}, offenders


def test_names_stay_unique_within_a_family():
    """去掉括注后不得重名：显示名 → ID 的反查靠名称唯一。"""
    for table, names in NAME_TABLES.items():
        assert len(set(names.values())) == len(names), table


# ── 标记：只加在族内默认型号上，按语言取值 ────────────────────────────


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
def test_default_model_wears_the_marker_of_the_current_language(lang):
    set_language(lang)
    marker = STRINGS[MARKER_KEY][lang]
    names = {"m1": "Model One", "m2": "Model Two"}

    labels, current = model_choices(["m1", "m2"], names, "m1", default="m1")
    assert labels == ["Model One" + marker, "Model Two"]
    assert current == "Model One" + marker

    # 选的不是默认型号：当前值不带标记
    labels, current = model_choices(["m1", "m2"], names, "m2", default="m1")
    assert current == "Model Two"
    assert labels.count("Model One" + marker) == 1


def test_dropdowns_without_a_family_default_carry_no_marker():
    """画质档位不是模型族：原样列出，不加标记。"""
    labels, current = model_choices(["auto", "high"], {"auto": "Auto", "high": "High"}, "auto")
    assert labels == ["Auto", "High"]
    assert current == "Auto"


@pytest.mark.parametrize("label_lang", ["zh-CN", "en"])
@pytest.mark.parametrize("ui_lang", ["zh-CN", "en"])
def test_marker_is_stripped_in_either_language(label_lang, ui_lang):
    """向导开着的时候切换了语言，保存时仍能把带标记的选项映射回 ID。"""
    set_language(ui_lang)
    marked = "Model One" + STRINGS[MARKER_KEY][label_lang]
    assert model_id_from_display(marked, {"Model One": "m1"}, "m1") == "m1"


def test_unmarked_and_unknown_labels_resolve_as_before():
    set_language("en")
    name_to_id = {"Model One": "m1"}
    assert model_id_from_display("Model One", name_to_id, "m1") == "m1"
    assert model_id_from_display("vendor/snapshot-3", name_to_id, "m1") == "vendor/snapshot-3"
    assert model_id_from_display("", name_to_id, "m1") == "m1"


# ── 真实向导 ──────────────────────────────────────────────────────────


def _combobox_for(widget, var):
    for child in widget.winfo_children():
        if isinstance(child, ttk.Combobox) and str(child.cget("textvariable")) == var._name:
            return child
        hit = _combobox_for(child, var)
        if hit is not None:
            return hit
    return None


def _destroy(win):
    import tkinter as tk

    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
@pytest.mark.parametrize(
    ("module_name", "cls_name", "cfg_key", "var_name", "default", "names"),
    MODEL_ROWS,
    ids=[row[2] for row in MODEL_ROWS],
)
def test_wizard_marks_the_family_default_and_saves_its_id(
    app, lang, module_name, cls_name, cfg_key, var_name, default, names
):
    """下拉里只有默认型号带标记，当前值就是它；原样保存写回的是 ID 而不是带标记的文案。"""
    set_language(lang)
    marker = STRINGS[MARKER_KEY][lang]
    real, _cfg_backup = app
    cls = getattr(importlib.import_module(module_name), cls_name)
    saved: dict = {}
    win = cls(real.root, dict(DEFAULT_CONFIG), lambda new_cfg: saved.update(new_cfg))
    try:
        var = getattr(win, var_name)
        box = _combobox_for(win, var)
        values = list(box.cget("values"))
        marked = [value for value in values if value.endswith(marker)]
        assert marked == [names[default] + marker], (values, lang)
        assert var.get() == names[default] + marker
        # 其余条目就是目录里的中性名
        assert set(values) == {names[m] + (marker if m == default else "") for m in names}
        win._save()
    finally:
        _destroy(win)
    assert saved[cfg_key] == default


def test_every_model_dropdown_of_both_wizards_is_covered():
    """两个向导里的每个模型下拉都在上表里有一行；新增一族时这 里会先失败。"""
    from pathlib import Path

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    pattern = re.compile(
        r'model_choices\(\s*[A-Z0-9_]+_(?:MODELS|MODEL_ORDER),\s*[A-Z0-9_]+_NAMES,\s*self\.cfg\.get\(\s*"([a-z_]+)"'
    )
    found = {
        file_name: set(pattern.findall((ui_dir / file_name).read_text(encoding="utf-8")))
        for file_name in ("wizard_free.py", "wizard_paid.py")
    }
    assert found == {
        "wizard_free.py": {"gemini_model", "dashscope_model"},
        "wizard_paid.py": {
            "gpt_image_model",
            "replicate_model",
            "ark_model",
            "bfl_model",
            "xai_model",
            "fal_model",
            "recraft_model",
            "minimax_model",
        },
    }, found
