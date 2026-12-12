"""tests/test_menu_controller.py — 菜单栏「数据」菜单里的“打开文件夹/日志”。

os.startfile 在目标不存在（例如日志文件还没写过）时抛 OSError；此前的
写法让异常直接落进 Tk 回调，点了没有任何反应。
"""

from __future__ import annotations

from unittest.mock import Mock

from config.i18n import _


def _find_menu_entry(root, cascade_label: str, entry_label: str):
    menubar = root.nametowidget(root.cget("menu"))
    for i in range(menubar.index("end") + 1):
        if menubar.type(i) == "cascade" and menubar.entrycget(i, "label") == cascade_label:
            sub = root.nametowidget(menubar.entrycget(i, "menu"))
            for j in range(sub.index("end") + 1):
                if sub.type(j) == "command" and sub.entrycget(j, "label").strip() == entry_label:
                    return sub, j
    raise AssertionError(f"菜单里找不到 {cascade_label} → {entry_label}")


def test_open_log_launches_the_file(app, monkeypatch):
    import services.application.menu_controller as mc

    real, _saved = app
    started = []
    monkeypatch.setattr(mc.os, "startfile", lambda path: started.append(path))
    sub, index = _find_menu_entry(real.root, _("menu_data"), _("menu_open_log"))

    sub.invoke(index)

    assert started == [mc.LOG_FILE]


def test_open_data_dir_launches_the_folder(app, monkeypatch):
    import services.application.menu_controller as mc

    real, _saved = app
    started = []
    monkeypatch.setattr(mc.os, "startfile", lambda path: started.append(path))
    sub, index = _find_menu_entry(real.root, _("menu_data"), _("menu_open_data_dir"))

    sub.invoke(index)

    assert started == [mc.APP_DIR]


def test_unopenable_target_is_reported_instead_of_raising(app, monkeypatch):
    import services.application.menu_controller as mc

    real, _saved = app
    shown = Mock()

    def _missing(path):
        raise FileNotFoundError(2, "系统找不到指定的文件", path)

    monkeypatch.setattr(mc.os, "startfile", _missing)
    monkeypatch.setattr(mc.messagebox, "showerror", shown)
    sub, index = _find_menu_entry(real.root, _("menu_data"), _("menu_open_log"))

    sub.invoke(index)  # 旧实现：OSError 直接从 Tk 回调里抛出

    shown.assert_called_once()
    assert mc.LOG_FILE in shown.call_args.args[1]
