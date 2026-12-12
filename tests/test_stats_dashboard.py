"""统计看板单例语义回归测试。

历史缺陷：StatsDashboard 是普通类、内部 Toplevel 为局部变量，
App._show_stats 的懒单例判断对其调用 winfo_exists/lift 直接 AttributeError，
导致二次打开静默失败、看板内刷新按钮（销毁后重建路径）崩溃。
"""

import threading
import time
import tkinter as tk
from datetime import datetime

import ui.stats_dashboard as sd


def _open(app):
    real, _ = app
    real._show_stats()
    return real, real._stats_win


def test_stats_dashboard_reopen_without_error(app):
    real, dash = _open(app)
    assert dash is not None
    assert dash.winfo_exists()

    # 模拟用户关闭窗口后再次打开 —— 不得抛 AttributeError
    dash.win.destroy()
    real._show_stats()
    assert real._stats_win.winfo_exists()
    real._stats_win.win.destroy()
    real._stats_win = None


def test_stats_dashboard_refresh_recreates_window(app):
    real, dash = _open(app)
    dash.win.destroy()

    real._show_stats()
    second = real._stats_win
    assert second is not dash
    assert second.winfo_exists()
    second.win.destroy()
    real._stats_win = None


def test_stats_dashboard_lift_and_focus_delegate(app):
    real, dash = _open(app)
    # 单例 else 分支调用的两个方法必须真实存在且可用
    dash.lift()
    dash.focus_force()
    assert isinstance(dash.win, tk.Toplevel)
    dash.win.destroy()
    real._stats_win = None


def test_stats_queries_run_off_main_thread(app, monkeypatch):
    """大历史量下统计查询必须在后台线程执行，主线程只负责渲染。"""
    year = datetime.now().year
    started = threading.Event()
    thread_names: list[str] = []

    def fake_stats():
        thread_names.append(threading.current_thread().name)
        started.set()
        return {
            "total": 0,
            "favorites": 0,
            "today": 0,
            "week": 0,
            "month": 0,
            "providers": [],
            "daily": [],
            "top_tags": [],
        }

    monkeypatch.setattr(sd, "get_stats", fake_stats)
    monkeypatch.setattr(sd, "get_generation_streak", lambda: 0)
    monkeypatch.setattr(sd, "get_available_years", lambda: [year])
    monkeypatch.setattr(sd, "get_year_heatmap", lambda _y: {})
    monkeypatch.setattr(sd, "get_year_stats", lambda y: {"year": y, "total": 0, "best_month": None, "best_day": None})
    monkeypatch.setattr(sd, "estimate_history_cost", lambda: {"total": 0, "paid_count": 0, "avg": 0, "by_provider": {}})

    real, _ = app
    real._show_stats()
    dash = real._stats_win
    try:
        assert started.wait(3.0)
        assert thread_names and thread_names[0] != "MainThread"
    finally:
        dash.win.destroy()
        real._stats_win = None


def test_stats_load_failure_reports_toast(app, monkeypatch):
    """后台查询失败必须在主线程给出回执，且不能因 except 作用域丢变量。"""

    def boom():
        raise RuntimeError("synthetic stats failure")

    monkeypatch.setattr(sd, "get_stats", boom)
    monkeypatch.setattr(sd, "get_year_heatmap", lambda _y: {})
    monkeypatch.setattr(sd, "get_year_stats", lambda y: {"year": y, "total": 0, "best_month": None, "best_day": None})

    real, _ = app
    toasts: list[tuple[str, str]] = []

    def record_toast(msg, level="info"):
        toasts.append((msg, level))
        try:
            real.root.quit()  # 收到回执立即退出 mainloop
        except tk.TclError:
            pass

    monkeypatch.setattr(real, "_toast", record_toast)
    real._show_stats()
    dash = real._stats_win
    try:
        # worker 通过 win.after 投递回执，需要真实 mainloop（update() 不算）
        real.root.after(3000, real.root.quit)
        real.root.mainloop()
        assert toasts, "failure toast was not delivered"
        assert "synthetic stats failure" in toasts[0][0]
    finally:
        dash.win.destroy()
        real._stats_win = None


# ══════════ 滚轮 / 线程模型 / 小屏适配 ══════════

_YEAR = datetime.now().year
_EMPTY_STATS = {
    "total": 0,
    "favorites": 0,
    "today": 0,
    "week": 0,
    "month": 0,
    "providers": [],
    "daily": [],
    "top_tags": [],
}


def _fake_data(monkeypatch, heatmap=None):
    monkeypatch.setattr(sd, "get_stats", lambda: dict(_EMPTY_STATS))
    monkeypatch.setattr(sd, "get_generation_streak", lambda: 0)
    monkeypatch.setattr(sd, "get_available_years", lambda: [_YEAR])
    monkeypatch.setattr(sd, "get_year_heatmap", heatmap or (lambda _y: {}))
    monkeypatch.setattr(sd, "get_year_stats", lambda y: {"year": y, "total": 0, "best_month": None, "best_day": None})
    monkeypatch.setattr(sd, "estimate_history_cost", lambda: {"total": 0, "paid_count": 0, "avg": 0, "by_provider": {}})


def _pump(win, done, timeout: float = 5.0) -> bool:
    """跑真正的事件循环直到条件满足。

    工作线程经 ``win.after`` 投递的回执只在 mainloop 运行期间被接收，
    单靠 ``update()`` 处理不到；这里用一小段一小段的 mainloop 轮询。
    """
    root = win._root()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.after(15, root.quit)
        root.mainloop()
        if done():
            return True
    return bool(done())


def _find(widgets, pred):
    for w in widgets:
        if pred(w):
            return w
        hit = _find(w.winfo_children(), pred)
        if hit is not None:
            return hit
    return None


def _scroll_canvas(win):
    """承载整页内容的主滚动画布（配置了 yscrollcommand，且不画热力格）。"""
    return _find(
        win.winfo_children(),
        lambda w: isinstance(w, tk.Canvas) and str(w.cget("yscrollcommand")) and not w.find_withtag("cell"),
    )


def _heatmap_canvas(win):
    return _find(win.winfo_children(), lambda w: isinstance(w, tk.Canvas) and w.find_withtag("cell"))


def _open_scrollable(app, monkeypatch):
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    dash.win.minsize(700, 300)
    dash.win.geometry("1100x400")  # 内容比窗口高，页面才可滚动
    dash.win.update()
    return real, dash


def _wheel(widget, delta: int) -> None:
    widget.event_generate("<MouseWheel>", delta=delta, x=20, y=20)
    widget.update()


def test_wheel_keeps_scrolling_after_another_window_used_the_global_binding(app, monkeypatch):
    """bind_all 是进程级的唯一槽位：别的窗口（向导/对比窗）一开一关，
    看板的滚轮不能跟着失效。"""
    _fake_data(monkeypatch)
    real, dash = _open_scrollable(app, monkeypatch)
    try:
        cv = _scroll_canvas(dash.win)
        assert cv.yview()[1] < 1.0, "内容应比窗口高，否则无法验证滚动"

        other = tk.Toplevel(real.root)  # 复现配置向导/对比窗的旧做法：占用后解绑全局槽位
        other.bind_all("<MouseWheel>", lambda _e: None)
        other.unbind_all("<MouseWheel>")
        other.destroy()

        _wheel(cv, -120)

        assert cv.yview()[0] > 0.0, "另一个窗口解绑全局滚轮后，看板滚不动了"
    finally:
        dash.win.destroy()
        real._stats_win = None


def test_small_wheel_deltas_add_up_to_a_scroll(app, monkeypatch):
    """高分辨率滚轮/触控板单次增量小于 120，不能被整除成 0 而完全滚不动。"""
    _fake_data(monkeypatch)
    real, dash = _open_scrollable(app, monkeypatch)
    try:
        cv = _scroll_canvas(dash.win)

        _wheel(cv, -40)
        assert cv.yview()[0] == 0.0, "不足一格时先不动"
        _wheel(cv, -40)
        _wheel(cv, -40)

        assert cv.yview()[0] > 0.0
    finally:
        dash.win.destroy()
        real._stats_win = None
