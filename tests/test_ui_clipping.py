"""界面文字不被容器裁切。

Tk 的 pack / grid 在容器比内容小的时候会把后放进去的控件压窄或压矮，文字
就被截掉一截。这里从两个方向守：

· 高 DPI：标题栏 / 工具栏这类「固定高度、不随内容撑开」的容器，高度必须
  跟着字体缩放走，否则 150% 缩放时栏里的标题与按钮上下被裁
· 窗口宽度：按钮行放不下时要换行，说明文字要折行，不能把按钮压窄
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import pytest

from config.fonts import init_fonts
from config.i18n import init_language, set_language
from config.settings import DEFAULT_CONFIG
from config.ui_geometry import scaled

_TEXT_CONTROLS = (tk.Button, tk.Label, tk.Checkbutton, tk.Radiobutton, ttk.Button, ttk.Checkbutton)
_TOLERANCE = 4


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _pump(root, times: int = 10):
    for _ in range(times):
        root.after(15, root.quit)
        root.mainloop()


def _shrunk(window, *, width: bool, height: bool):
    found = []
    for widget in _descendants(window):
        if not isinstance(widget, _TEXT_CONTROLS) or not widget.winfo_ismapped():
            continue
        text = str(widget.cget("text"))
        if not text.strip():
            continue
        deficit_w = widget.winfo_reqwidth() - widget.winfo_width()
        deficit_h = widget.winfo_reqheight() - widget.winfo_height()
        if (width and deficit_w > _TOLERANCE) or (height and deficit_h > _TOLERANCE):
            found.append(
                f"{type(widget.winfo_toplevel()).__name__} {type(widget).__name__} "
                f"-{max(deficit_w, 0)}x{max(deficit_h, 0)} {text[:30]!r}"
            )
    return found


def _fresh_app(tk_root, monkeypatch):
    """在当前 Tk 缩放系数下新建一个完整 App（夹具里的 App 是会话初建好的）。"""
    import data.repository as repo
    import ui.app as app_mod

    repo._set_test_db(":memory:")
    repo.init_db()
    cfg = dict(DEFAULT_CONFIG)
    cfg["show_wizard_on_start"] = False
    monkeypatch.setattr(app_mod, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(app_mod, "save_config", lambda _cfg: None)
    top = tk.Toplevel(tk_root)
    top.withdraw()
    app = app_mod.App(top)
    # 放不下设计尺寸的屏幕上 App 会直接最大化；高 DPI 模拟需要窗口按缩放后的
    # 设计尺寸摆开（普通状态的 Toplevel 可以超出屏幕），否则内容被竖向压扁，
    # 量到的是屏幕太矮而不是控件本身的问题
    top.state("normal")
    top.geometry(f"{scaled(top, 1380)}x{scaled(top, 920)}")
    return app, cfg


def _close(widget):
    for name in ("grab_release", "destroy"):
        try:
            getattr(widget, name)()
        except (tk.TclError, AttributeError):
            pass


def test_fixed_bars_grow_with_the_font_scale(tk_root, monkeypatch, emulate_ui_scale):
    """150% 缩放：各窗口固定高度的栏里，文字控件不得比自身需要的高度矮。

    高 DPI 用夹具放大字体点数与缩放系数来模拟。此前靠改 tk scaling：Tk 按字体
    描述串缓存字体对象，只要有控件在用就一直留着，tk scaling 只影响之后新建的
    字体。全量顺序下前面的用例留下了仍在占用这些字体串的控件，这里新建的窗口
    拿到的还是原尺寸字体——把主窗口顶栏高度改回写死的 50px 做突变验证，全量
    依然全绿；单跑本文件时才抓得到。
    """
    init_fonts()
    init_language(DEFAULT_CONFIG)
    emulate_ui_scale(1.5)
    low = []
    try:
        real, cfg = _fresh_app(tk_root, monkeypatch)
        top = real.root
        from ui import viewer as viewer_mod
        from ui.wizard_free import ConfigWizard
        from ui.wizard_llm import LLMWizard
        from ui.wizard_paid import PaidWizard

        opened = []
        try:
            real.content._queue_panel.add_task("job", "1024x1024", [])
            opened.append(viewer_mod.ImageViewerWindow(real))
            for cls in (ConfigWizard, PaidWizard, LLMWizard):
                win = cls(top, dict(cfg), lambda _c: None)
                try:
                    win.grab_release()
                except tk.TclError:
                    pass
                opened.append(win)
            real._open_prompt_wizard()
            opened.append(real._prompt_wizard)
            real._show_stats()
            opened.append(real._stats_win.win)
            _pump(tk_root)
            windows = [top, *opened]
            real._prompt_wizard._show_tmpl_tab()  # 模板页的分类条也是固定高度
            _pump(tk_root)
            for window in windows:
                low += _shrunk(window, width=False, height=True)
        finally:
            for widget in reversed(opened):
                _close(widget)
            for attr in ("_prompt_wizard", "_stats_win", "_viewer_win"):
                setattr(real, attr, None)
            _close(top)
    finally:
        set_language("zh-CN")
    assert low == [], low


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
def test_no_text_is_cut_off_when_the_window_is_narrow(app, lang):
    """按钮行放不下时换行、说明文字折行：带文字的控件不得比自身需要的宽度窄。"""
    set_language(lang)
    real, _cfg_backup = app
    root = real.root
    from ui.wizard_free import ConfigWizard
    from ui.wizard_llm import LLMWizard
    from ui.wizard_paid import PaidWizard

    narrow = []
    try:
        for cls in (ConfigWizard, PaidWizard, LLMWizard):
            win = cls(root, dict(real.cfg), lambda _cfg: None)
            try:
                win.grab_release()
            except tk.TclError:
                pass
            _pump(root)
            narrow += _shrunk(win, width=True, height=False)
            min_w, min_h = win.minsize()
            win.geometry(f"{min_w}x{min_h}")
            _pump(root)
            narrow += _shrunk(win, width=True, height=False)
            _close(win)
        real._open_prompt_wizard()
        wizard = real._prompt_wizard
        for show_tab in (wizard._show_param_tab, wizard._show_tmpl_tab):
            show_tab()
            _pump(root)
            narrow += _shrunk(wizard, width=True, height=False)
            min_w, min_h = wizard.minsize()
            wizard.geometry(f"{min_w}x{min_h}")
            _pump(root)
            narrow += _shrunk(wizard, width=True, height=False)
    finally:
        if getattr(real, "_prompt_wizard", None) is not None:
            _close(real._prompt_wizard)
            real._prompt_wizard = None
        set_language("zh-CN")
    assert narrow == [], narrow


def _widen_font(widget, factor: float) -> None:
    """Give one widget a copy of its font with the point size scaled by ``factor``."""
    spec = widget.cget("font")
    if isinstance(spec, tuple):
        family, size, *rest = spec
        widget.config(font=(family, int(size * factor), *rest))
        return
    widened = tkfont.Font(font=spec).copy()
    widened.config(size=int(widened.actual("size") * factor))
    widget.config(font=widened)


def test_prompt_wizard_text_survives_fonts_that_are_twenty_percent_wider(app):
    """字体比本机宽两成时，最小窗口下也不能有文字被压窄。

    CI 的 Windows Server 上没有微软雅黑，由系统字体顶替，粗体的模板名称
    相对更宽：本机刚好放得下的「更多精细控制」按钮与模板名称 / 尺寸提示
    同行布局，在那里被挤出几十像素。
    """
    set_language("en")
    real, _cfg_backup = app
    root = real.root
    try:
        real._open_prompt_wizard()
        wizard = real._prompt_wizard
        _pump(root)
        targets = [wizard._adv_toggle]
        wizard._show_tmpl_tab()
        _pump(root)
        for card, _cat_color in wizard._tmpl_cards.values():
            head = card.winfo_children()[0]
            targets += head.winfo_children()[:2]  # 模板名称、尺寸提示
        assert len(targets) > 10, "没有找到模板卡片的标题行"
        for widget in targets:
            _widen_font(widget, 1.2)
        min_w, min_h = wizard.minsize()
        wizard.geometry(f"{min_w}x{min_h}")
        narrow = []
        for show_tab in (wizard._show_param_tab, wizard._show_tmpl_tab):
            show_tab()
            _pump(root)
            narrow += _shrunk(wizard, width=True, height=False)
    finally:
        if getattr(real, "_prompt_wizard", None) is not None:
            _close(real._prompt_wizard)
            real._prompt_wizard = None
        set_language("zh-CN")
    assert narrow == [], narrow
