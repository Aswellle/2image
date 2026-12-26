"""统计看板单例语义回归测试。

历史缺陷：StatsDashboard 是普通类、内部 Toplevel 为局部变量，
App._show_stats 的懒单例判断对其调用 winfo_exists/lift 直接 AttributeError，
导致二次打开静默失败、看板内刷新按钮（销毁后重建路径）崩溃。
"""

import calendar
import threading
import time
import tkinter as tk
from datetime import datetime

import pytest

import ui.stats_dashboard as sd
from config.i18n import _, set_language
from config.ui_geometry import scaled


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


def test_refresh_clicks_do_not_stack_full_table_queries(app, monkeypatch):
    """连点刷新：每次都是全表扫描，查询不能叠成多个线程同时跑。"""
    from config.i18n import _

    gate = threading.Event()
    calls: list[str] = []

    def slow_heatmap(_y):
        calls.append(threading.current_thread().name)
        gate.wait(5.0)
        return {}

    _fake_data(monkeypatch, heatmap=slow_heatmap)
    real, _saved = app
    real._show_stats()  # 首次加载卡在查询里
    dash = real._stats_win
    try:
        assert _pump(dash.win, lambda: len(calls) == 1)
        refresh = _find(
            dash.win.winfo_children(),
            lambda w: isinstance(w, tk.Button) and w.cget("text") == _("stats_refresh"),
        )
        assert refresh is not None

        for _ in range(5):
            refresh.invoke()
        time.sleep(0.2)
        assert len(calls) == 1, "上一轮查询还没结束，新一轮就起了线程"

        gate.set()
        assert _pump(dash.win, lambda: len(calls) == 2 and _heatmap_canvas(dash.win) is not None)
        time.sleep(0.1)
        assert len(calls) == 2, "多次点击只应补跑最后一次请求"
    finally:
        gate.set()
        dash.win.destroy()
        real._stats_win = None


def test_csv_export_runs_off_the_main_thread_and_reports_back(app, monkeypatch, tmp_path):
    import services.stats_export as export_mod

    _fake_data(monkeypatch)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    threads: list[str] = []
    toasts: list[tuple[str, str]] = []
    logs: list[str] = []
    monkeypatch.setattr(real, "_toast", lambda msg, level="info": toasts.append((msg, level)))
    monkeypatch.setattr(real, "_log", logs.append)
    target = tmp_path / "stats.csv"
    monkeypatch.setattr(dash, "_export_common", lambda ext, filetypes: str(target))

    def build(path):
        threads.append(threading.current_thread().name)
        return 7

    monkeypatch.setattr(export_mod, "build_stats_csv", build)
    try:
        dash._export_csv()

        assert _pump(dash.win, lambda: bool(toasts))
        assert threads and threads[0] != "MainThread", "导出在界面线程里同步执行，会卡住窗口"
        assert toasts[0][1] == "success" and "stats.csv" in toasts[0][0]
        assert any("7 行" in line for line in logs)
    finally:
        dash.win.destroy()
        real._stats_win = None


def test_export_failure_is_reported_from_the_worker(app, monkeypatch, tmp_path):
    import services.stats_export as export_mod

    _fake_data(monkeypatch)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    toasts: list[tuple[str, str]] = []
    monkeypatch.setattr(real, "_toast", lambda msg, level="info": toasts.append((msg, level)))
    monkeypatch.setattr(dash, "_export_common", lambda ext, filetypes: str(tmp_path / "share.png"))

    def boom(_path):
        raise OSError("disk full")

    monkeypatch.setattr(export_mod, "render_share_image", boom)
    try:
        dash._export_share_image()

        assert _pump(dash.win, lambda: bool(toasts))
        assert toasts[0][1] == "error" and "disk full" in toasts[0][0]
    finally:
        dash.win.destroy()
        real._stats_win = None


def test_heatmap_shrinks_to_stay_inside_a_narrow_window(app, monkeypatch):
    """固定 850px 宽的热力图在窄窗口里会被两侧裁掉（1 月与 12 月）。"""
    _fake_data(monkeypatch)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    try:
        assert _pump(dash.win, lambda: _heatmap_canvas(dash.win) is not None)
        cv = _heatmap_canvas(dash.win)
        host = cv.master
        cells = len(cv.find_withtag("cell"))
        # 只画所选年份的日子：上一年落在第一列的几天不再补成空格子
        assert cells == (366 if calendar.isleap(_YEAR) else 365)
        wide = cv.winfo_width()
        assert wide >= scaled(dash.win, 800)

        dash.win.minsize(600, 600)
        # 窄窗口按缩放基准取宽：高缩放机器上窗口、字体与热力图几何同步放大
        narrow = scaled(dash.win, 700)
        dash.win.geometry(f"{narrow}x600")
        # 容器的 Configure 事件排在几何更新之后，等画布真正完成重排再断言
        assert _pump(dash.win, lambda: host.winfo_width() < narrow and cv.winfo_width() <= host.winfo_width()), (
            "窗口变窄后热力图没有跟着收缩，两端被裁切"
        )
        assert cv.winfo_width() < wide, "窗口变窄后格子应当收缩"
        right_edge = max(cv.bbox(item)[2] for item in cv.find_withtag("cell"))
        assert 0 <= right_edge <= cv.winfo_width()
        assert len(cv.find_withtag("cell")) == cells, "缩窄后 12 个月的格子必须一格不少"
    finally:
        dash.win.destroy()
        real._stats_win = None


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
def test_heatmap_names_the_most_active_month(app, monkeypatch, lang):
    """信息行的最活跃月份用月份名；英文此前把月份当数字传进文案，显示成「month: 12」。"""
    _fake_data(monkeypatch)
    monkeypatch.setattr(
        sd,
        "get_year_stats",
        lambda y: {"year": y, "total": 7, "best_month": {"m": f"{y}-03", "cnt": 7}, "best_day": None},
    )
    set_language(lang)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    try:
        assert _pump(dash.win, lambda: _heatmap_canvas(dash.win) is not None)
        text = str(dash._hmap_stat_lbl.cget("text"))
        assert _("stats_best_month", month=_("stats_month_3"), count=7) in text
    finally:
        dash.win.destroy()
        real._stats_win = None
        set_language("zh-CN")


def _canvas_text_problems(cv) -> list[str]:
    """画布上的文字项越出画布边缘（被裁切）或彼此重叠。尺寸取画布的设定值，与排版时机无关。"""
    w, h = int(cv.cget("width")), int(cv.cget("height"))
    seen: list[tuple[str, tuple]] = []
    problems: list[str] = []
    for item in cv.find_all():
        if cv.type(item) != "text":
            continue
        box = tuple(cv.bbox(item))
        text = cv.itemcget(item, "text")
        if box[0] < 0 or box[1] < 0 or box[2] > w or box[3] > h:
            problems.append(f"{text!r} 越出画布 {box}，画布 {w}x{h}")
        for other, obox in seen:
            if box[0] < obox[2] and obox[0] < box[2] and box[1] < obox[3] and obox[1] < box[3]:
                problems.append(f"{text!r} 与 {other!r} 重叠")
        seen.append((text, box))
    return problems


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
@pytest.mark.parametrize("ui_scale_factor", [1.0, 1.5])
def test_heatmap_labels_are_never_cut_off(app, monkeypatch, emulate_ui_scale, lang, ui_scale_factor):
    """月份 / 星期 / 图例文字不被画布边缘裁切、不互相重叠。

    画布几何原先写死 96dpi 像素值而字体随缩放变大：150% 下 12 个月份标签的
    顶部各被裁掉 5px，中文图例「较少」左缘也被裁。几何改为与字体同步放大后，
    在原始缩放与 150% 两种情况下都不应有裁切。
    """
    _fake_data(monkeypatch)
    set_language(lang)
    emulate_ui_scale(ui_scale_factor)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    try:
        assert _pump(dash.win, lambda: _heatmap_canvas(dash.win) is not None)
        assert _canvas_text_problems(_heatmap_canvas(dash.win)) == []
    finally:
        dash.win.destroy()
        real._stats_win = None
        set_language("zh-CN")


def _date_labels(cv):
    """画布上含「-」的文字项（近 7 天趋势图的 MM-DD 日期标签）：(外框, 文字)，按横坐标排序。"""
    return sorted(
        (cv.bbox(item), cv.itemcget(item, "text"))
        for item in cv.find_all()
        if cv.type(item) == "text" and "-" in cv.itemcget(item, "text")
    )


def _daily_canvas(win):
    """近 7 天趋势图画布：按它画着的 7 个日期标签来找。

    不能按「没有格子项的画布」找：热力图画布在首绘之前同样没有格子项，会先被匹配到。
    """
    return _find(win.winfo_children(), lambda w: isinstance(w, tk.Canvas) and len(_date_labels(w)) == 7)


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
@pytest.mark.parametrize("ui_scale_factor", [1.0, 1.5])
def test_daily_chart_date_labels_keep_their_spacing(app, monkeypatch, emulate_ui_scale, lang, ui_scale_factor):
    """近 7 天趋势图的日期标签彼此留有空隙，文字不越出画布。

    画布与柱距原先写死 96dpi 像素值而字体随缩放变大：150% 下 7 个「MM-DD」标签
    各约 44px 宽、柱距只有 46px，首尾相接连成一串。
    """
    days = 7
    _fake_data(monkeypatch)
    monkeypatch.setattr(
        sd, "get_stats", lambda: dict(_EMPTY_STATS, daily=[(f"12-{20 + i}", i % 4) for i in range(days)])
    )
    set_language(lang)
    emulate_ui_scale(ui_scale_factor)
    real, _saved = app
    real._show_stats()
    dash = real._stats_win
    try:
        assert _pump(dash.win, lambda: _daily_canvas(dash.win) is not None), "近 7 天趋势图未绘制"
        cv = _daily_canvas(dash.win)
        assert _canvas_text_problems(cv) == []
        labels = _date_labels(cv)
        assert len(labels) == days, labels
        min_gap = round(8 * ui_scale_factor)
        for (left, text), (right, next_text) in zip(labels, labels[1:]):
            gap = right[0] - left[2]
            assert gap >= min_gap, f"日期标签 {text!r} 与 {next_text!r} 只隔 {gap}px（应不少于 {min_gap}px）"
    finally:
        dash.win.destroy()
        real._stats_win = None
        set_language("zh-CN")


def test_rank_colors_are_readable_on_the_panel():
    """标签热度排名数字：第 3 名与之后的名次原先对比度只有 3.2:1 / 2.1:1。"""
    import re
    from pathlib import Path

    from config.theme import C

    source = Path(sd.__file__).read_text(encoding="utf-8")
    line = next(text for text in source.splitlines() if text.strip().startswith("RANK_COLORS = "))
    colors = [hex_color or C[token] for hex_color, token in re.findall(r'"(#[0-9a-fA-F]{6})"|C\["(\w+)"\]', line)]
    assert len(colors) == 4, line

    def _luminance(hex_color: str) -> float:
        r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

    panel = _luminance(C["panel"])
    for fg in colors:
        ratio = (_luminance(fg) + 0.05) / (panel + 0.05)
        assert ratio >= 4.5, f"{fg} 在面板底色上的对比度只有 {ratio:.2f}:1"
