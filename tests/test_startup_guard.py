"""tests/test_startup_guard.py — 启动失败与回调异常不再静默。

发布版没有控制台（stderr 为 None）：Tk 回调里的未捕获异常、启动阶段的
异常、stdlib logging 的告警此前都会无声消失。用户看到的是「点了没反应」
或「双击图标后什么都没发生」，调试日志里也没有任何记录。
"""

from __future__ import annotations

import logging
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
import services.logger as logger_mod
from config.i18n import _


def test_main_reports_startup_failure_and_exits_with_error_code(monkeypatch):
    reported = Mock()
    monkeypatch.setattr(main, "_run_app", Mock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(main, "_report_startup_failure", reported)

    with pytest.raises(SystemExit) as exc:
        main.main()

    assert exc.value.code == 1
    reported.assert_called_once()


def test_startup_failure_writes_traceback_and_tells_user_where(tmp_path, monkeypatch):
    import config.settings as settings

    log = tmp_path / "2image" / "debug.log"
    monkeypatch.setattr(settings, "LOG_FILE", str(log))
    box = Mock()
    monkeypatch.setattr(main.tk, "Tk", Mock(return_value=box))
    shown = Mock()
    monkeypatch.setattr("tkinter.messagebox.showerror", shown)

    try:
        raise RuntimeError("db is locked")
    except RuntimeError:
        main._report_startup_failure()

    text = log.read_text(encoding="utf-8")
    assert "[启动失败]" in text
    assert "Traceback" in text and "RuntimeError: db is locked" in text

    shown.assert_called_once()
    title, body = shown.call_args.args
    assert "启动失败" in title
    assert "RuntimeError: db is locked" in body
    assert str(log) in body  # 用户知道去哪里找完整信息
    box.withdraw.assert_called_once()
    box.destroy.assert_called_once()


def test_startup_failure_dialog_is_skipped_when_even_tk_fails(monkeypatch):
    def _no_tk(*args, **kwargs):
        raise OSError("no display")

    monkeypatch.setattr(main.tk, "Tk", _no_tk)
    monkeypatch.setattr("tkinter.messagebox.showerror", Mock())

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        main._report_startup_failure()  # 不得二次抛出


def test_callback_exception_is_logged_and_shown_to_user(monkeypatch, capsys):
    root = SimpleNamespace()
    app = SimpleNamespace(_toast=Mock())
    logged = Mock()
    monkeypatch.setattr(main, "log_to_file", logged)

    main._install_exception_reporters(root, app)

    try:
        raise ValueError("button blew up")
    except ValueError:
        root.report_callback_exception(*sys.exc_info())

    assert logged.call_count == 1
    assert "ValueError: button blew up" in logged.call_args.args[0]
    app._toast.assert_called_once_with(_("status_unexpected_error"), "error")
    assert "ValueError: button blew up" in capsys.readouterr().err  # 开发环境仍输出到控制台


def test_callback_exception_survives_a_broken_ui(monkeypatch):
    root = SimpleNamespace()

    def _broken(*args, **kwargs):
        raise RuntimeError("widgets are gone")

    monkeypatch.setattr(main, "log_to_file", Mock())
    main._install_exception_reporters(root, SimpleNamespace(_toast=_broken))

    root.report_callback_exception(ValueError, ValueError("x"), None)  # 不得二次抛出


def test_stdlib_warnings_reach_the_debug_log(monkeypatch):
    logged: list = []
    monkeypatch.setattr(logger_mod, "log_to_file", lambda msg: logged.append(msg))
    monkeypatch.setattr(logger_mod, "_BRIDGE_INSTALLED", False)
    root_logger = logging.getLogger()
    before = [h for h in root_logger.handlers if isinstance(h, logger_mod._FileLogHandler)]
    added = []
    try:
        logger_mod.install_stdlib_bridge()
        logger_mod.install_stdlib_bridge()  # 幂等：不会装两个
        # 数这里新装上去的，而不是根 logger 上的总数：总数还取决于别的用例
        # 有没有留下 handler
        added = [h for h in root_logger.handlers if isinstance(h, logger_mod._FileLogHandler) and h not in before]
        assert len(added) == 1

        logging.getLogger("audit.probe").warning("migrate %s failed", "row")
        logging.getLogger("audit.probe").info("below threshold")
    finally:
        for handler in added:
            root_logger.removeHandler(handler)

    assert logged == ["[WARNING] audit.probe: migrate row failed"]
