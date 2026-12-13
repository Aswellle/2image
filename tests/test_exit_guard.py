"""主窗口退出守卫测试。

历史缺陷：主窗口未注册 WM_DELETE_WINDOW 处理，生成/队列进行中
Alt+F4 直接销毁 Tk，守护线程随窗口静默消失，无任何确认。
"""

from unittest.mock import MagicMock, patch


def test_close_with_active_tasks_asks_and_aborts_on_no(app):
    real, _ = app
    real._has_active_tasks = MagicMock(return_value=True)
    with patch("ui.app.messagebox.askyesno", return_value=False) as ask, patch.object(real.root, "destroy") as destroy:
        real._on_close_request()
    ask.assert_called_once()
    destroy.assert_not_called()


def test_close_with_active_tasks_proceeds_on_yes(app):
    real, _ = app
    real._has_active_tasks = MagicMock(return_value=True)
    with patch("ui.app.messagebox.askyesno", return_value=True) as ask, patch.object(real.root, "destroy") as destroy:
        real._on_close_request()
    ask.assert_called_once()
    destroy.assert_called_once()


def test_close_without_tasks_destroys_without_asking(app):
    real, _ = app
    real._has_active_tasks = MagicMock(return_value=False)
    with patch("ui.app.messagebox.askyesno") as ask, patch.object(real.root, "destroy") as destroy:
        real._on_close_request()
    ask.assert_not_called()
    destroy.assert_called_once()


def test_has_active_tasks_reflects_controller_state(app):
    """主按钮在生成期保持可点（兼作取消），在飞探测须走控制器标志。"""
    real, _ = app
    real.gen_controller._running = True
    assert real._has_active_tasks() is True
    real.gen_controller._running = False
    assert real._has_active_tasks() is False


def test_has_active_tasks_includes_batch_and_queue(app):
    """批量变体与队列同样是后台任务，关窗守卫必须覆盖。"""
    real, _ = app
    real.gen_controller._running = False
    real.content._batch_panel._running = True
    assert real._has_active_tasks() is True
    real.content._batch_panel._running = False
    real.content._queue_panel._running = True
    assert real._has_active_tasks() is True
    real.content._queue_panel._running = False
    assert real._has_active_tasks() is False


def test_exit_hooks_run_before_the_window_is_destroyed(app):
    """退出前回调（例如更新完成标记）先于窗口销毁执行；其中一个出错不挡关窗。"""
    real, _ = app
    calls: list[str] = []
    real._has_active_tasks = MagicMock(return_value=False)
    real.add_exit_hook(lambda: calls.append("first"))
    real.add_exit_hook(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    real.add_exit_hook(lambda: calls.append("last"))

    with patch.object(real.root, "destroy", side_effect=lambda: calls.append("destroy")) as destroy:
        real._on_close_request()

    assert calls == ["first", "last", "destroy"]
    destroy.assert_called_once()


def test_exit_hooks_do_not_run_when_the_user_cancels_the_close(app):
    real, _ = app
    calls: list[str] = []
    real._has_active_tasks = MagicMock(return_value=True)
    real.add_exit_hook(lambda: calls.append("hook"))

    with patch("ui.app.messagebox.askyesno", return_value=False), patch.object(real.root, "destroy") as destroy:
        real._on_close_request()

    assert calls == []
    destroy.assert_not_called()
