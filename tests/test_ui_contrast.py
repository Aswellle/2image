"""界面文字的对比度（WCAG AA：正文 4.5:1）。

主按钮 / 徽标 / 选中标签页的白字此前压在主色 hl（#e94560）上，只有 3.8:1；
向导与词库面板里另有几处各自为政的配色（白字压在浅绿、橙色上，深紫字压在
卡片上）。这里从三个层面守住：

· 令牌：白字所在的高亮底色必须达标
· 源码：不得再出现「底色 = hl、文字 = 白」的控件
· 运行时：把主窗口与各二级窗口真正建出来，逐个读取文字控件的前景 / 底色
"""

from __future__ import annotations

import ast
from pathlib import Path

import tkinter as tk

from config.theme import DARK_THEME as C
from ui.button_states import contrast_ratio, press_color

AA_NORMAL_TEXT = 4.5
_WHITE = {"white", "#ffffff", "#fff"}
_ROOT = Path(__file__).resolve().parent.parent
_SCAN_DIRS = ("ui", "services/application")


def _is_theme_key(node: ast.AST, key: str) -> bool:
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == key
        and isinstance(node.value, ast.Name)
        and node.value.id in ("C", "DARK_THEME")
    )


def _is_white(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip().lower() in _WHITE
    return _is_theme_key(node, "text_inverse")


def test_highlight_button_background_reaches_aa_in_every_state():
    for background in (C["hl_deep"], press_color(None, C["hl_deep"])):
        assert contrast_ratio("#ffffff", background) >= AA_NORMAL_TEXT, background


def test_no_white_text_is_placed_on_the_plain_highlight_color():
    offenders = []
    for folder in _SCAN_DIRS:
        for path in sorted((_ROOT / folder).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                background = keywords.get("bg") or keywords.get("background")
                foreground = keywords.get("fg") or keywords.get("foreground")
                if background is not None and _is_theme_key(background, "hl") and foreground is not None:
                    if _is_white(foreground):
                        offenders.append(f"{path.relative_to(_ROOT)}:{node.lineno}")
    assert offenders == [], offenders


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _hex_color(root, value: str) -> str | None:
    value = str(value).strip()
    if len(value) == 7 and value.startswith("#"):
        return value.lower()
    if len(value) == 4 and value.startswith("#"):
        return "#" + "".join(ch * 2 for ch in value[1:])
    if value.startswith("System") or not value:
        return None
    try:
        raw = root.winfo_rgb(value)
    except tk.TclError:
        return None
    return "#%02x%02x%02x" % (raw[0] // 257, raw[1] // 257, raw[2] // 257)


def _low_contrast_text(root):
    found = []
    for widget in _descendants(root):
        if not isinstance(widget, (tk.Button, tk.Label, tk.Checkbutton, tk.Radiobutton)):
            continue
        text = str(widget.cget("text"))
        if not text.strip():
            continue
        fg, bg = str(widget.cget("fg")), str(widget.cget("bg"))
        if str(widget.cget("state")) == "disabled":
            # 禁用态显示的是 disabledforeground，fg 不参与渲染
            fg = str(widget.cget("disabledforeground"))
        fg_hex, bg_hex = _hex_color(root, fg), _hex_color(root, bg)
        if not fg_hex or not bg_hex:
            continue
        ratio = contrast_ratio(fg_hex, bg_hex)
        if ratio < AA_NORMAL_TEXT:
            window = type(widget.winfo_toplevel()).__name__
            found.append(f"{window} {type(widget).__name__} {fg_hex} on {bg_hex} = {ratio:.2f} {text[:30]!r}")
    return found


def _seed_history():
    from data import repository

    entries = []
    for index, tags in enumerate(("风景,旅行", "产品图", "插画")):
        entry = repository.add_entry(f"seed {index}", "", f"seed-{index}.png", "Pollinations/flux")
        repository.update_tags(entry["id"], tags)
        entries.append(entry)
    repository.toggle_favorite(entries[0]["id"], True)


def test_every_text_label_in_the_opened_windows_reaches_aa(app):
    from config.i18n import set_language
    from ui.wizard_free import ConfigWizard
    from ui.wizard_llm import LLMWizard
    from ui.wizard_paid import PaidWizard

    set_language("zh-CN")
    real, _cfg_backup = app
    root = real.root
    before = {str(w) for w in root.winfo_children() if isinstance(w, tk.Toplevel)}
    try:
        _seed_history()
        real._refresh_hist()
        for cls in (ConfigWizard, PaidWizard, LLMWizard):
            win = cls(root, dict(real.cfg), lambda _cfg: None)
            try:
                win.grab_release()
            except tk.TclError:
                pass
        for opener in (
            "_open_prompt_wizard",
            "_open_phrase_panel",
            "_show_stats",
            "_open_app_settings",
            "_open_about",
            "_show_shortcuts",
        ):
            getattr(real, opener)()
        root.update()
        low = _low_contrast_text(root)
    finally:
        for widget in root.winfo_children():
            if isinstance(widget, tk.Toplevel) and str(widget) not in before:
                try:
                    widget.grab_release()
                    widget.destroy()
                except tk.TclError:
                    pass
        for attr in ("_free_wizard", "_paid_wizard", "_prompt_win", "_stats_win", "_about_win"):
            setattr(real, attr, None)
        set_language("zh-CN")
    assert low == [], low
