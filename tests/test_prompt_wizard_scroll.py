"""提示词助手参数页的滚动：窗口不够高时，表单下半部分仍要能到达。

参数表单原本固定不滚动。窗口高度被屏幕钳制（720p 高的屏幕上只有约 680 像素）
或高 DPI 缩放时，展开「更多精细控制」后表单比可视区域高出一大截，「额外补充」
输入框被挤出窗口，且没有任何办法滚到它。

wheel 事件用 event_generate 直接投递到控件上（与指针位置无关），逐个验证：
普通标签、维度行的下拉框、右栏的结果框各自滚动的是什么。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest

from config.fonts import init_fonts
from config.i18n import init_language
from config.settings import DEFAULT_CONFIG


@pytest.fixture
def wizard(tk_root, mock_app):
    init_fonts()
    init_language(DEFAULT_CONFIG)
    mock_app.root = tk_root
    mock_app.cfg = dict(DEFAULT_CONFIG)
    from ui.prompt_wizard import PromptWizard

    w = PromptWizard(mock_app)
    tk_root.update()
    yield w
    try:
        w.destroy()
    except tk.TclError:
        pass


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _entry_for(win, var):
    for widget in _descendants(win):
        if isinstance(widget, tk.Entry) and str(widget.cget("textvariable")) == var._name:
            return widget
    raise AssertionError("没有找到绑定该变量的输入框")


def _short_window(wizard, tk_root):
    """展开高级维度并把窗口缩到允许的最小尺寸：表单一准比可视区域高。"""
    wizard._toggle_advanced_dims()
    min_w, min_h = wizard.minsize()
    wizard.geometry(f"{min_w}x{min_h}")
    tk_root.update()
    return wizard._param_canvas


def test_extra_field_is_reachable_when_the_form_is_taller_than_the_view(wizard, tk_root):
    canvas = _short_window(wizard, tk_root)
    assert canvas.yview()[1] < 1.0, "展开高级维度后表单应比可视区域高，否则无法验证滚动"

    canvas.yview_moveto(1.0)
    tk_root.update()

    entry = _entry_for(wizard, wizard.extra_var)
    top = entry.winfo_rooty()
    bottom = top + entry.winfo_height()
    view_top = canvas.winfo_rooty()
    view_bottom = view_top + canvas.winfo_height()
    assert view_top <= top and bottom <= view_bottom, "滚到底后「额外补充」输入框仍不在可视区域内"


def test_generate_button_stays_inside_the_short_window(wizard, tk_root):
    _short_window(wizard, tk_root)

    btn = wizard._gen_btn
    assert btn.winfo_rooty() + btn.winfo_height() <= wizard.winfo_rooty() + wizard.winfo_height()
    assert btn.winfo_ismapped()


def test_wheel_over_a_label_scrolls_the_form(wizard, tk_root):
    canvas = _short_window(wizard, tk_root)
    canvas.yview_moveto(0.0)
    tk_root.update()
    assert canvas.yview()[0] == 0.0

    label = next(w for w in _descendants(wizard._param_frame) if isinstance(w, tk.Label))
    label.event_generate("<MouseWheel>", delta=-240, x=2, y=2)
    tk_root.update()

    assert canvas.yview()[0] > 0.0, "滚轮落在表单标签上没有滚动表单"


def test_wheel_over_a_dimension_combobox_scrolls_without_changing_the_value(wizard, tk_root):
    canvas = _short_window(wizard, tk_root)
    canvas.yview_moveto(0.0)
    tk_root.update()
    row = wizard._dim_style
    before = row.var.get()
    assert isinstance(row._cb, ttk.Combobox)

    row._cb.event_generate("<MouseWheel>", delta=-240, x=2, y=2)
    tk_root.update()

    assert canvas.yview()[0] > 0.0, "滚轮落在维度下拉框上没有滚动表单"
    assert row.var.get() == before, "滚动表单时悄悄改掉了已选的维度"


def test_wheel_over_the_result_pane_does_not_scroll_the_form(wizard, tk_root):
    canvas = _short_window(wizard, tk_root)
    canvas.yview_moveto(0.0)
    tk_root.update()

    wizard._pos_box.event_generate("<MouseWheel>", delta=-240, x=2, y=2)
    tk_root.update()

    assert canvas.yview()[0] == 0.0, "指针在右栏时不应滚动左栏的参数表单"
