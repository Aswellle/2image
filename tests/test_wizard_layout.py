"""配置向导的版式一致性（真实 Tk，隔离配置目录）。

· 免费向导里手填的模型框与其他输入行同一套外观，位置和其他模型行一致
· 不占接口编号的分区（变体质量模式）用普通标题，不再挂字母徽标
"""

from __future__ import annotations

import tkinter as tk

from config.i18n import _
from config.settings import DEFAULT_CONFIG
from config.theme import DARK_THEME as C


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


def test_openrouter_model_field_matches_the_other_inputs(app):
    """OpenRouter 的模型框与密钥行同一套外观，并排在链接按钮之后。

    此前它是一块光板输入框——没有输入井和空闲绿边，还矮一截——而且插在
    链接按钮前面；Gemini 与通义万相的模型行都在按钮之后。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    w = ConfigWizard(a.root, dict(DEFAULT_CONFIG), lambda _c: None)
    try:
        entry = w.or_model_entry
        well = entry.master
        assert int(well.cget("highlightthickness")) == 1, "模型框没有空闲绿边"
        assert str(well.cget("highlightbackground")) == C["ok"]
        assert not [c for c in well.winfo_children() if isinstance(c, tk.Button)], "模型框不该有眼睛按钮"

        # entry → 输入井 → 行 → 可滚动内容区
        content = entry.master.master.master
        order = [str(c) for c in content.pack_slaves()]
        key_row = str(w.or_entry.master.master)
        model_row = str(entry.master.master)
        assert order.index(model_row) > order.index(key_row)
        between = content.pack_slaves()[order.index(key_row) + 1 : order.index(model_row)]
        assert any(isinstance(c, tk.Button) for f in between for c in f.winfo_children()), "模型行没有排在链接按钮之后"
    finally:
        _destroy(w)


def test_quality_section_is_a_plain_unnumbered_header(app):
    """变体质量模式是设置项，不是第 13 个接口：不再挂「Q」徽标。

    旧版用字母徽标冒充编号，标题紧贴徽标没有间距，和其他分区对不齐。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    w = ConfigWizard(a.root, dict(DEFAULT_CONFIG), lambda _c: None)
    try:
        labels = [lbl for lbl in _descendants(w) if isinstance(lbl, tk.Label)]
        texts = [str(lbl.cget("text")) for lbl in labels]
    finally:
        _destroy(w)

    assert not [t for t in texts if t.strip() == "Q"], "变体质量分区仍在用 Q 徽标"
    assert any(t.strip() == _("wz_qual_title") for t in texts)
    # 编号徽标仍从 1 连续到 12
    numbered = sorted(int(t) for t in texts if t.strip().isdigit())
    assert numbered == list(range(1, 13)), numbered
