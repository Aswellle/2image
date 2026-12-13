"""tests/test_settings_window.py — 应用偏好设置窗口的保存顺序回归。

此前先改内存配置再写盘：写盘失败时弹了错误提示，内存里的值却已经是
新值，与磁盘不一致（重启后「已保存」的设置消失）。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from unittest.mock import patch

from config.i18n import _


def _descendants(widget):
    todo = [widget]
    while todo:
        w = todo.pop()
        for child in w.winfo_children():
            todo.append(child)
            yield child


def _find(widget, cls, predicate):
    return next(w for w in _descendants(widget) if isinstance(w, cls) and predicate(w))


def _size_combo(win) -> ttk.Combobox:
    return _find(win, ttk.Combobox, lambda w: "1024x1024" in tuple(w.cget("values")))


def _save_button(win) -> tk.Button:
    return _find(win, tk.Button, lambda w: w.cget("text") == _("btn_save"))


def _open(a):
    from ui.settings_windows import AppSettingsWindow

    return AppSettingsWindow(a)


def test_save_failure_leaves_in_memory_config_untouched(app):
    a, _saved = app
    win = _open(a)
    try:
        before = dict(a.cfg)
        win.setvar(str(_size_combo(win).cget("textvariable")), "1280x720")

        with (
            patch("ui.settings_windows.save_config", side_effect=OSError("disk full")) as save,
            patch("ui.settings_windows.messagebox.showerror") as err,
        ):
            _save_button(win).invoke()

        save.assert_called_once()
        err.assert_called_once()
        assert a.cfg == before  # 内存配置没有被提前改掉
        assert a.content.szv.get() == before["default_size"]
    finally:
        win.destroy()


def test_save_success_writes_merged_copy_then_updates_memory(app):
    a, _saved = app
    win = _open(a)
    try:
        before = dict(a.cfg)
        win.setvar(str(_size_combo(win).cget("textvariable")), "1280x720")

        with patch("ui.settings_windows.save_config") as save:
            _save_button(win).invoke()

        written = save.call_args.args[0]
        assert written == {**before, "default_size": "1280x720"}
        assert written is not a.cfg  # 落盘的是合并后的副本
        assert a.cfg["default_size"] == "1280x720"
        assert a.content.szv.get() == "1280x720"
    finally:
        win.destroy()


def test_custom_default_size_is_kept_and_shown(app):
    """下拉之外的自定义尺寸（手改配置）照常显示并沿用，不换回下拉里的选项。"""
    a, _saved = app
    a.cfg["default_size"] = "2048x2048"
    win = _open(a)
    try:
        assert win.getvar(str(_size_combo(win).cget("textvariable"))) == "2048x2048"
    finally:
        win.destroy()


def test_unparseable_default_size_shows_a_valid_option(app):
    a, _saved = app
    a.cfg["default_size"] = "not-a-size"
    win = _open(a)
    try:
        assert win.getvar(str(_size_combo(win).cget("textvariable"))) == "1024x1024"
    finally:
        win.destroy()
