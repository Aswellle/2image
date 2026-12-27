"""配置向导的版式与文案一致性（真实 Tk，隔离配置目录）。

· 手填的模型框 / 可选 Key 行与其他输入行同一套外观，位置和其他分区一致
· 不占接口编号的分区（变体质量模式、自动路由与付费预算）用普通标题，不再挂徽标
· 两个向导同一套零件：标题栏写窗口标题，分区带连续编号，说明卡同一组配色
· 提到向导的句子一律用窗口标题，不另起叫法
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont

from config.fonts import F
from config.i18n import STRINGS, _
from config.settings import DEFAULT_CONFIG
from config.theme import DARK_THEME as C

_ROOT = Path(__file__).resolve().parents[1]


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


def _content_rows(win) -> list:
    """向导可滚动内容区里按界面顺序排好的各行。"""
    entry = win.oai_ent if hasattr(win, "oai_ent") else win.sf_entry
    return _rows(entry)[0]


def _badge_of(row):
    """分区头一行返回它的徽标文字，其余行返回 None。"""
    kids = row.winfo_children()
    if kids and isinstance(kids[0], tk.Label) and str(kids[0].cget("bg")) == C["hl_deep"]:
        return str(kids[0].cget("text")).strip()
    return None


def _numbered_sections(win) -> list[tuple[str, str]]:
    """带编号徽标的分区：[(徽标文字, 分区标题), …]，按界面顺序。"""
    return [
        (_badge_of(row), str(row.winfo_children()[1].cget("text")).strip())
        for row in _content_rows(win)
        if _badge_of(row)
    ]


def _rows_between(slaves: list, start: int, end: int) -> list:
    return slaves[start + 1 : end]


def _open(cls, app_obj):
    _real, _cfg_backup = app_obj
    return cls(_real.root, dict(DEFAULT_CONFIG), lambda _c: None)


def _section_widgets(win, badge: str) -> list:
    """某个编号分区从头到下一个分区头之间的全部控件。"""
    rows = _content_rows(win)
    badges = [_badge_of(row) for row in rows]
    start = badges.index(badge)
    end = next(i for i in range(start + 1, len(rows)) if badges[i] is not None)
    return [c for row in rows[start:end] for c in _descendants(row)]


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
    # 编号徽标仍从 1 连续到 11
    numbered = sorted(int(t) for t in texts if t.strip().isdigit())
    assert numbered == list(range(1, 12)), numbered


def test_checkbox_labels_do_not_repeat_the_indicator():
    """复选框 / 单选按钮自己会画勾选标记，文案里不能再放一个。

    Pollinations 的启用项曾是「☑ ✅ 启用 …」，一行里两个勾。
    """
    starts = [STRINGS[key][lang].lstrip() for key in ("wz_poll_enable", "wz_poll_website") for lang in ("zh-CN", "en")]
    repeated = [text for text in starts if text.startswith(("✅", "☑", "☑️", "✔", "✓"))]
    assert repeated == [], repeated


def test_wizard_headers_repeat_the_window_title_in_one_font(app):
    """标题栏的大标题就是窗口标题，两个向导同一字号。

    免费向导的窗口叫「免费接口配置」，标题栏却写「配置接口密钥」，看不出
    这里配的是哪一档；付费向导则为同一句话单开了一个文案键。
    """
    from ui.wizard_free import ConfigWizard
    from ui.wizard_paid import PaidWizard

    specs = set()
    for cls in (ConfigWizard, PaidWizard):
        w = _open(cls, app)
        try:
            header = w.winfo_children()[0]
            title_lbl = next(c for c in header.winfo_children() if isinstance(c, tk.Label))
            assert str(title_lbl.cget("text")) == w.title(), cls.__name__
            actual = tkfont.Font(root=w, font=title_lbl.cget("font")).actual()
            specs.add((actual["family"], actual["size"], actual["weight"]))
        finally:
            _destroy(w)
    wanted = tkfont.Font(root=app[0].root, font=F["title"]).actual()
    assert specs == {(wanted["family"], wanted["size"], wanted["weight"])}, specs


def test_paid_wizard_numbers_its_sections(app):
    """付费向导的分区与免费向导同一套编号徽标，连续不跳号。

    此前付费向导用表情符号当分区图标（💡 / 🎨 / 🌲 …），和免费向导的
    编号对不上。
    """
    from ui.wizard_paid import PaidWizard

    w = _open(PaidWizard, app)
    try:
        numbered = _numbered_sections(w)
        texts = [str(lbl.cget("text")) for lbl in _descendants(w) if isinstance(lbl, tk.Label)]
    finally:
        _destroy(w)

    assert [badge for badge, _title in numbered] == [str(n) for n in range(1, 11)], numbered
    # 自动路由是设置项，不占编号
    assert any(t.strip() == _("wizard_paid_routing_section_title") for t in texts)
    assert not [t for t in texts if t.strip() in ("11", "🧭")], "自动路由分区仍在挂编号 / 图标"


def test_nano_banana_pro_section_points_to_the_shared_gemini_key(app):
    """Nano Banana Pro 与免费向导的 Gemini 共用 Key：说明卡交代去处，这里不再放输入框。"""
    from ui.wizard_paid import PaidWizard

    w = _open(PaidWizard, app)
    try:
        widgets = _section_widgets(w, "6")
        # 窗口销毁后控件查询会抛 TclError，先把要断言的内容取出来
        entries = [c for c in widgets if isinstance(c, tk.Entry)]
        buttons = [str(b.cget("text")) for b in widgets if isinstance(b, tk.Button)]
        card = " ".join(str(lbl.cget("text")) for lbl in widgets if isinstance(lbl, tk.Label))
    finally:
        _destroy(w)

    assert entries == [], "Nano Banana Pro 不该有自己的密钥输入框"
    assert buttons == [_("wizard_paid_nb_key_btn")]
    assert str(STRINGS["wizard_free_title"]["zh-CN"]).lstrip("🆓 ").strip() in card, card


def test_nano_banana_pro_copy_names_the_free_wizard_by_its_window_title():
    """说明卡按窗口标题指路，两种语言都指得过去。"""
    for lang in ("zh-CN", "en"):
        title = STRINGS["wizard_free_title"][lang].lstrip("🆓 ").strip()
        assert title in STRINGS["wizard_paid_nb_info_1"][lang], (lang, title)


def test_pro_entry_copy_states_its_budget_bucket_on_both_sides():
    """双入口只差预算口径：两边说明卡写同一个官方单价，并各写清自己计入哪个预算、另一条入口计入哪个。"""
    buckets = {"zh-CN": ("付费日预算", "免费档超额日预算"), "en": ("daily paid budget", "free-tier overage budget")}
    for lang, (paid_bucket, overage_bucket) in buckets.items():
        paid_card = " ".join(STRINGS[f"wizard_paid_nb_info_{n}"][lang] for n in (2, 3, 4)).lower()
        free_card = " ".join(STRINGS[f"wz_gm_info{n}"][lang] for n in (4, 5)).lower()
        for card in (paid_card, free_card):
            assert "$0.134" in card, (lang, "两边写同一个官方单价")
        # 付费档入口：自己计入付费日预算，另一条入口计入超额预算；免费档入口对称
        assert paid_bucket in STRINGS["wizard_paid_nb_info_3"][lang].lower(), lang
        assert overage_bucket in STRINGS["wizard_paid_nb_info_4"][lang].lower(), lang
        assert overage_bucket in STRINGS["wz_gm_info4"][lang].lower(), lang
        assert paid_bucket in STRINGS["wz_gm_info5"][lang].lower(), lang


def test_paid_info_cards_wear_the_free_wizard_colours(app):
    """两个向导的说明卡同一组底色与字色（此前付费向导的卡片更深、字更暗）。"""
    from ui.wizard_free import ConfigWizard
    from ui.wizard_paid import PaidWizard

    styles = {}
    for cls in (ConfigWizard, PaidWizard):
        w = _open(cls, app)
        try:
            found = set()
            for row in _content_rows(w):
                for lbl in _descendants(row):
                    if isinstance(lbl, tk.Label) and str(lbl.cget("text")).startswith("•"):
                        found.add((str(lbl.cget("bg")), str(lbl.cget("fg"))))
            styles[cls.__name__] = found
        finally:
            _destroy(w)
    assert styles == {"ConfigWizard": {(C["card"], C["sub"])}, "PaidWizard": {(C["card"], C["sub"])}}, styles


# ── 向导的叫法 ──────────────────────────────────────────────────────
# 窗口标题是「免费接口配置」「付费接口配置」/ Free API Keys / Paid API Keys。
# 只有工具栏上两个按钮为了省宽度用简称（「免费配置」「付费配置」）。
WIZARD_NAME_ALLOWLIST = {"btn_free_config", "btn_paid_config", "wizard_free_title", "wizard_paid_title"}
LEGACY_WIZARD_NAMES = (
    "Free Config",
    "Paid Config",
    "Provider Setup",
    "Paid API Setup",
    "Free API Configuration",
    "Paid API Config",
    "free settings",
    "paid-provider settings",
    "Free setup",
    "free provider wizard",
    "「🆓 免费配置」",
    "「💎 付费配置」",
    "「免费配置」",
    "「付费配置」",
    "「💎 付费接口配置」",
    "「🆓 免费接口配置」",
)


def test_messages_call_the_wizards_by_their_window_titles():
    """提到向导的文案统一用窗口标题。

    此前同一个向导在各类消息里有七八种叫法：Free Config / Paid Config /
    Free API Configuration / Paid API Setup / free settings /
    paid-provider settings，中文则是「免费配置」「付费接口配置」混用，用户
    要自己猜指的是不是同一个窗口。
    """
    found = []
    for key, locales in STRINGS.items():
        if key in WIZARD_NAME_ALLOWLIST:
            continue
        for lang, text in locales.items():
            found += [f"{key}[{lang}]: {name}" for name in LEGACY_WIZARD_NAMES if name in text]
    assert found == [], found


def test_provider_errors_call_the_wizards_by_their_window_titles():
    """不经文案表、直接写在 provider 与错误码表里的中文提示同样。"""
    found = []
    for path in sorted((_ROOT / "services").rglob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            found += [
                f"{path.relative_to(_ROOT)}:{lineno}: {name}"
                for name in LEGACY_WIZARD_NAMES
                if name.startswith("「") and name in line
            ]
    assert found == [], found
