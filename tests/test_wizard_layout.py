"""配置向导的版式一致性（真实 Tk，隔离配置目录）。

· 手填的模型框 / 可选 Key 行与其他输入行同一套外观，位置和其他分区一致
· 不占接口编号的分区（变体质量模式）用普通标题，不再挂字母徽标
"""

from __future__ import annotations

import tkinter as tk

from config.i18n import STRINGS, _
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


def _rows(entry: tk.Entry) -> tuple[list, int]:
    """输入框所在行在可滚动内容区的 pack 序列，返回 (整份序列, 该行的下标)。

    entry → 输入井 → 行 → 可滚动内容区
    """
    content = entry.master.master.master
    slaves = content.pack_slaves()
    return slaves, [str(s) for s in slaves].index(str(entry.master.master))


def _rows_between(slaves: list, start: int, end: int) -> list:
    return slaves[start + 1 : end]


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

        slaves, key_row = _rows(w.or_entry)
        model_row = [str(s) for s in slaves].index(str(entry.master.master))
        assert model_row > key_row
        between = _rows_between(slaves, key_row, model_row)
        assert any(isinstance(c, tk.Button) for f in between for c in f.winfo_children()), "模型行没有排在链接按钮之后"
    finally:
        _destroy(w)


def test_key_rows_come_before_their_link_buttons(app):
    """每个分区的输入行排在它自己的链接按钮前面。

    Pollinations 的可选 Key 行此前挂在「官网」按钮下面，是全部分区里唯一
    按钮在输入行之前的。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    w = ConfigWizard(a.root, dict(DEFAULT_CONFIG), lambda _c: None)
    try:
        problems = []
        for name, entry in (("Pollinations", w.pk_entry), ("OpenRouter", w.or_entry), ("硅基流动", w.sf_entry)):
            slaves, row = _rows(entry)
            nxt = slaves[row + 1] if row + 1 < len(slaves) else None
            has_button = nxt is not None and any(isinstance(c, tk.Button) for c in nxt.winfo_children())
            if not has_button:
                problems.append(f"{name}: 输入行的下一行不是链接按钮（{nxt}）")
    finally:
        _destroy(w)
    assert problems == [], problems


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


def test_checkbox_labels_do_not_repeat_the_indicator():
    """复选框 / 单选按钮自己会画勾选标记，文案里不能再放一个。

    Pollinations 的启用项曾是「☑ ✅ 启用 …」，一行里两个勾。
    """
    starts = [STRINGS[key][lang].lstrip() for key in ("wz_poll_enable", "wz_poll_website") for lang in ("zh-CN", "en")]
    repeated = [text for text in starts if text.startswith(("✅", "☑", "☑️", "✔", "✓"))]
    assert repeated == [], repeated
