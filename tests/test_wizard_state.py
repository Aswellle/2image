"""配置向导启动选项状态回归测试（真实 Tk，隔离配置目录）。"""

from __future__ import annotations

from config.settings import DEFAULT_CONFIG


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
        try:
            if w.winfo_exists():
                w.destroy()
        except Exception:
            pass

    assert saved["show_wizard_on_start"] is False


def test_free_wizard_save_failure_keeps_window_and_dirty(app, monkeypatch):
    """配置落盘失败时不能当作已保存关闭窗口，否则用户修改静默丢失。"""
    from unittest.mock import patch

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
        try:
            if w.winfo_exists():
                w.destroy()
        except Exception:
            pass
