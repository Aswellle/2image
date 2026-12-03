"""统计看板单例语义回归测试。

历史缺陷：StatsDashboard 是普通类、内部 Toplevel 为局部变量，
App._show_stats 的懒单例判断对其调用 winfo_exists/lift 直接 AttributeError，
导致二次打开静默失败、看板内刷新按钮（销毁后重建路径）崩溃。
"""

import threading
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
