"""配置向导的状态回归测试（真实 Tk，隔离配置目录）。

· 「下次启动不再显示」勾选项与 show_wizard_on_start 的反向绑定
· 落盘失败不关闭窗口
· 会写进配置的控件都算「未保存的更改」
"""

from __future__ import annotations

import tkinter as tk
from unittest.mock import patch

from config.settings import DEFAULT_CONFIG


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


def test_free_wizard_startup_checkbox_roundtrip(app):
    """「下次启动不再显示」勾选项必须与 show_wizard_on_start 反向绑定。

    历史缺陷：初始值取了正向 show_wizard_on_start，默认显示为已勾选；
    且 _save 之后 _on_close 又无条件把 show_wizard_on_start 写成 False，
    导致取消勾选也无法恢复启动显示。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG)
    cfg["show_wizard_on_start"] = True
    saved: dict = {}

    w = ConfigWizard(a.root, cfg, lambda new_cfg: saved.update(new_cfg))
    try:
        assert w.show_wiz_var.get() is False  # 默认不勾选「不再显示」
        w.show_wiz_var.set(True)
        w._save()
    finally:
        _destroy(w)

    assert saved["show_wizard_on_start"] is False


def test_free_wizard_save_failure_keeps_window_and_dirty(app, monkeypatch):
    """配置落盘失败时不能当作已保存关闭窗口，否则用户修改静默丢失。"""
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG)
    w = ConfigWizard(a.root, cfg, lambda _new_cfg: None)
    try:
        w.sf_var.set("sk-test")
        assert w._dirty is True

        def _boom(_cfg):
            raise OSError("disk full")

        monkeypatch.setattr("config.settings.save_config", _boom)
        with patch("ui.wizard_free.messagebox.showerror") as err:
            w._save()
        err.assert_called_once()
        assert w._dirty is True
        assert w.winfo_exists()
    finally:
        _destroy(w)


def test_free_wizard_pollinations_toggle_counts_as_a_change(app):
    """启用 / 停用 Pollinations 会写进配置：不保存就关闭必须先确认。

    此前只有各个 Key 输入框挂了改动跟踪，单独切换这个开关再点关闭，
    改动没有确认就被丢弃。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    w = ConfigWizard(a.root, dict(DEFAULT_CONFIG), lambda _new_cfg: None)
    try:
        w.poll_enabled_var.set(not w.poll_enabled_var.get())
        assert w._dirty is True, "切换 Pollinations 开关不算改动"

        with patch("ui.wizard_free.messagebox.askyesno", return_value=False) as ask:
            w._on_close()
        ask.assert_called_once()
        assert w.winfo_exists(), "选了「不关闭」窗口却关了"
    finally:
        _destroy(w)
