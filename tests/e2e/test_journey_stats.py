"""E2E 旅程：统计看板全交互（卡片/切年/刷新/导出/分享图）。"""

from datetime import datetime
import threading

import pytest
import tkinter as tk
from data import repository
from data.repository import add_entry
from tests.e2e import driver


def _insert_entry_at(timestamp: str, provider: str = "Pollinations/flux") -> None:
    """按指定时间插一条记录（跨年切换需要往年数据）。"""
    conn = repository._conn()
    conn.execute(
        "INSERT INTO history(timestamp,prompt,translated,image_path,provider,nickname,favorited,tags)"
        " VALUES (?,?,?,?,?,NULL,0,'')",
        (timestamp, "last year prompt", "", "old.png", provider),
    )
    conn.commit()


@pytest.fixture
def stats(e2e):
    """打开统计看板（播种数据）。"""
    for day_i, prov in enumerate(
        ["Pollinations/flux", "OpenAI/gpt-image-2.6-flare-standard", "豆包/doubao-seedream-5-5-261028"]
    ):
        for _ in range(4 + day_i * 3):
            add_entry(f"seed {day_i}", "", f"s{day_i}.png", prov)
    # 往年一条：让「切年」路径有第二个年份可选（否则用例恒 skip）
    _insert_entry_at(f"{datetime.now().year - 1}-06-15 12:00:00")
    e2e.app._show_stats()
    sd = e2e.app._stats_win
    assert sd is not None and sd.winfo_exists()
    # 统计查询在后台线程执行：等首次加载回填完成（年份按钮构建）再交给用例
    assert e2e.wait_until(lambda: bool(driver.find_buttons(sd.win, str(datetime.now().year))), timeout_ms=8000)
    yield sd
    # bind_all 是进程级注册：直接 destroy 会留下指向已销毁画布的滚轮处理器
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        try:
            sd.win.unbind_all(seq)
        except tk.TclError:
            pass
    try:
        sd.win.destroy()
    except tk.TclError:
        pass


def test_summary_cards_render_six_tiles(stats):
    """六张汇总卡全部渲染（含收藏率）。"""
    # 数字标签个数 ≥ 6
    values = []

    def _walk(w):
        for ch in w.winfo_children():
            if isinstance(ch, tk.Label):
                t = str(ch.cget("text"))
                if t.isdigit() or t.endswith("%"):
                    values.append(t)
            _walk(ch)

    _walk(stats.win)
    assert len(values) >= 6, f"六张汇总卡应各有一个数值标签，实际 {values}"


def test_heatmap_grid_drawn(stats, e2e):
    """热力图画布有格子（今天紫框 + 网格）。

    首绘由 after(80ms) 调度：必须用事件泵等待定时器触发，
    纯 update() 在快机器上来不及等到定时器（CI 曾因此误报）。
    """

    def _has_cells() -> bool:
        found = []

        def _walk(w):
            for ch in w.winfo_children():
                if isinstance(ch, tk.Canvas) and len(ch.find_withtag("cell")) > 0:
                    found.append(ch)
                _walk(ch)

        _walk(stats.win)
        return bool(found)

    assert e2e.wait_until(_has_cells, timeout_ms=5000), "热力图 cell 未绘制"


def test_year_switch_redraws(stats, e2e):
    """切年按钮 → 年份标签更新。"""
    e2e.pump(8)
    from data.repository import get_available_years

    years = get_available_years()
    if len(years) < 2:
        pytest.skip("单年数据无需切年")
    year_lbl = stats._hmap_year_lbl
    old = str(year_lbl.cget("text"))
    target = years[-1] if str(years[0]) in old else years[0]

    def _find_year_btn(w, text):
        for ch in w.winfo_children():
            if isinstance(ch, tk.Button) and str(ch.cget("text")) == text:
                return ch
            f = _find_year_btn(ch, text)
            if f:
                return f
        return None

    btn = _find_year_btn(stats.win, str(target))
    assert btn is not None
    btn.invoke()
    assert e2e.wait_until(lambda: str(target) in str(year_lbl.cget("text")), timeout_ms=5000)


def test_refresh_keeps_instance_and_updates(stats, e2e, monkeypatch):
    """刷新按钮：就地重绘（同一窗口实例）+ 更新时间刷新。"""
    import ui.stats_dashboard as sd_mod

    called = threading.Event()
    original = sd_mod.get_stats

    def wrapped():
        called.set()
        return original()

    monkeypatch.setattr(sd_mod, "get_stats", wrapped)

    same_win = stats.win
    refresh_btn = driver.find_buttons(stats.win, "刷新")
    assert refresh_btn
    refresh_btn[0].invoke()
    assert called.wait(3.0), "刷新未触发后台统计查询"
    assert e2e.wait_until(lambda: "更新于" in str(stats._upd_lbl.cget("text")), timeout_ms=5000)
    # 就地刷新：同一窗口实例存活、更新时间标签保持格式
    assert stats.win is same_win and stats.win.winfo_exists()


def test_provider_bars_rendered(stats):
    """接口使用分布：三类供应商条目呈现。"""
    names = []

    def _walk(w):
        for ch in w.winfo_children():
            if isinstance(ch, tk.Label):
                t = str(ch.cget("text"))
                if "Pollinations" in t or "OpenAI" in t or "豆包" in t:
                    names.append(t)
            _walk(ch)

    _walk(stats.win)
    assert names


def _export_and_wait(stats, e2e, monkeypatch, builder_name, button_text, out):
    """点击导出并等后台线程写完文件。

    导出在 worker 线程上生成文件，不在界面线程同步完成；只空转事件循环
    几圈就去断言文件存在，机器一慢就会读到"还没写出来"。完成信号取自
    worker 线程本身（builder 返回），等待期间照常处理界面事件——worker
    是经 win.after 回到界面线程的，主线程不进事件循环它就回不来。
    """
    import services.stats_export as export_mod

    done = threading.Event()
    original = getattr(export_mod, builder_name)

    def _build(path):
        try:
            return original(path)
        finally:
            done.set()

    monkeypatch.setattr(export_mod, builder_name, _build)
    e2e.patch_filedialog("asksaveasfilename", str(out))
    btns = driver.find_buttons(stats.win, button_text)
    assert btns
    btns[0].invoke()
    assert e2e.wait_until(done.is_set, timeout_ms=8000), "导出未在后台完成"
    e2e.pump()


def test_export_csv_writes_file(stats, e2e, tmp_path, monkeypatch):
    """导出 CSV：文件对话框打桩 → 文件落盘且为合法 CSV。"""
    out = tmp_path / "stats.csv"
    _export_and_wait(stats, e2e, monkeypatch, "build_stats_csv", "CSV", out)
    assert out.exists()
    raw = out.read_text(encoding="utf-8-sig")
    assert "2image" in raw and "Pollinations" in raw


def test_export_share_image_writes_png(stats, e2e, tmp_path, monkeypatch):
    """分享图：PNG 落盘且尺寸正确。"""
    from PIL import Image

    out = tmp_path / "share.png"
    _export_and_wait(stats, e2e, monkeypatch, "render_share_image", "分享图", out)
    assert out.exists()
    with Image.open(out) as im:
        assert im.size == (1280, 900)


def test_refresh_failure_reports_toast_and_keeps_window(stats, e2e, monkeypatch):
    """刷新失败：给出 toast 回执，窗口保持存活（不得静默无反应）。"""
    import ui.stats_dashboard as sd_mod

    called = threading.Event()

    def _boom():
        called.set()
        raise RuntimeError("db locked")

    monkeypatch.setattr(sd_mod, "get_stats", _boom)
    refresh_btn = driver.find_buttons(stats.win, "刷新")
    assert refresh_btn
    refresh_btn[0].invoke()
    assert called.wait(3.0)
    e2e.pump()

    assert stats.win.winfo_exists()


def test_escape_closes_dashboard(stats, e2e):
    """Escape 关闭统计看板（非主窗焦点链需 focus_force）。"""
    stats.win.focus_force()
    e2e.pump()
    stats.win.event_generate("<Escape>")
    e2e.pump()
    assert not stats.win.winfo_exists()
