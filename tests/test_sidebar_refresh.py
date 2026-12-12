"""tests/test_sidebar_refresh.py — 侧栏刷新/分批物化/收藏切换回归。

真实构造 HistorySidebar（mock_app + 内存库），覆盖：
  · 新刷新落在上一代分批链中间时，整页卡片仍能物化完
  · 清除搜索只触发一次刷新
  · 「加载更多」排在整页卡片之后
  · 星标第二次点击能取消收藏；写库失败有提示
  · 原地换色（选中/收藏/悬停）覆盖卡片上所有带底色的控件
"""

from __future__ import annotations

import tkinter as tk
from unittest.mock import MagicMock

import pytest

from config.fonts import init_fonts
from config.i18n import _
from config.theme import DARK_THEME as C
from data.repository import add_entry, get_all_entries
from ui.icons import glyph
from ui.sidebar import HistorySidebar


@pytest.fixture
def sidebar(tk_root, mock_app, in_memory_db):
    init_fonts()
    mock_app.root = tk_root
    frame = tk.Frame(tk_root)
    frame.pack()
    sb = HistorySidebar(frame, mock_app)
    tk_root.update()
    yield sb
    try:
        frame.destroy()
    except tk.TclError:
        pass


def _seed(n: int, prefix: str = "row") -> list[dict]:
    return [add_entry(f"{prefix} {i}", f"{prefix} {i}", f"{prefix}{i}.png", "P") for i in range(n)]


def _pump_until(root, done, limit: int = 600) -> bool:
    """驱动 Tk 事件循环直到条件满足（让 after(1) 分批物化、防抖定时器到点）。"""
    for _ in range(limit):
        root.update()
        if done():
            return True
        root.after(2)
    root.update()
    return bool(done())


def _wire_refresh(sb) -> list:
    """让 mock_app 像真实 App 一样把刷新转回侧栏，并记录调用次数。"""
    calls: list = []

    def _refresh(load_all=False, keep_scroll=False):
        calls.append(keep_scroll)
        sb._refresh_hist(load_all=load_all, keep_scroll=keep_scroll)

    sb.app._refresh_hist = _refresh
    sb.app._refresh_tag_stats = lambda: None
    return calls


# ── 分批物化 ──────────────────────────────────────────────────


def test_refresh_during_earlier_drain_still_materializes_whole_page(sidebar, in_memory_db, tk_root):
    """上一代的分批链还挂着回调时再次刷新，新页不能停在首批 12 张。"""
    _seed(30, "mid")

    sidebar._refresh_hist()
    sidebar._refresh_hist()  # 落在上一代分批链中间

    assert _pump_until(tk_root, lambda: len(sidebar._card_widgets) == 30)
    assert not sidebar._pending  # 队列全部排空，无残留


def test_stale_drain_callback_does_not_clear_new_schedule(sidebar, in_memory_db, tk_root):
    """旧代号的回调到点后，新代号的排程标志不能被它抹掉。"""
    _seed(30, "late")

    sidebar._refresh_hist()
    stale_gen = sidebar._hist_gen
    sidebar._refresh_hist()
    new_gen = sidebar._hist_gen

    sidebar._drain_pending(stale_gen)  # 旧链的 after 回调先到点
    assert sidebar._mater_scheduled == new_gen

    assert _pump_until(tk_root, lambda: len(sidebar._card_widgets) == 30)


def test_clear_search_refreshes_once_and_shows_all(sidebar, in_memory_db, tk_root):
    """清除搜索：搜索框 trace 的防抖刷新被取消，只保留显式的那一次。"""
    for i in range(30):
        add_entry(f"alpha {i}", f"alpha {i}", f"a{i}.png", "P")
    add_entry("zeta solo", "zeta solo", "z.png", "P")
    calls = _wire_refresh(sidebar)

    sidebar.sv.set("zeta")  # 唯一命中 1 条
    assert _pump_until(tk_root, lambda: sidebar._search_timer is None)
    assert len(sidebar._card_widgets) == 1

    sidebar._clear_search()
    assert sidebar._search_timer is None  # trace 排的 250ms 刷新已被取消
    assert _pump_until(tk_root, lambda: sidebar._filter_timer is None and len(sidebar._card_widgets) == 31)
    tk_root.after(300)  # 越过被取消的防抖窗口，确认没有第二次刷新
    assert calls.count(True) == 1


def test_show_more_button_sits_after_the_whole_page(sidebar, in_memory_db, tk_root):
    """满页时按钮等其余卡片全部追加后再排到列表末尾，而不是插在第 12 张后面。"""
    _seed(210, "page")

    sidebar._refresh_hist()
    assert getattr(sidebar, "_more_btn", None) is None  # 其余卡片还在队列里
    assert _pump_until(tk_root, lambda: getattr(sidebar, "_more_btn", None) is not None)
    assert len(sidebar._card_widgets) == 100
    assert str(sidebar.hi.winfo_children()[-1]) == str(sidebar._more_btn)

    sidebar._more_btn.invoke()
    assert getattr(sidebar, "_more_btn", None) is None
    assert _pump_until(tk_root, lambda: getattr(sidebar, "_more_btn", None) is not None)
    assert len(sidebar._card_widgets) == 200
    assert str(sidebar.hi.winfo_children()[-1]) == str(sidebar._more_btn)

    sidebar._more_btn.invoke()
    assert _pump_until(tk_root, lambda: len(sidebar._card_widgets) == 210)
    assert getattr(sidebar, "_more_btn", None) is None  # 最后一页：没有更多


def test_pending_more_button_is_dropped_by_a_new_refresh(sidebar, in_memory_db, tk_root):
    """按钮还挂着时又刷新：旧按钮作废，新页按自己的结果重新决定。"""
    _seed(150, "drop")
    add_entry("zulu marker", "zulu marker", "z.png", "P")
    sidebar._refresh_hist()
    assert sidebar._more_pending is not None

    sidebar.sv.set("zulu")  # 唯一命中 1 条
    sidebar._refresh_hist()
    assert _pump_until(tk_root, lambda: len(sidebar._card_widgets) == 1)
    assert getattr(sidebar, "_more_btn", None) is None
    assert sidebar._more_pending is None


# ── 收藏切换 ──────────────────────────────────────────────────


def test_second_click_on_star_removes_favorite(sidebar, in_memory_db, tk_root):
    """卡片未重建时星标也能来回切换：状态以卡片注册表为准，而不是建卡时的快照。"""
    (entry,) = _seed(1, "fav")
    sidebar._refresh_hist()
    tk_root.update()
    cd = sidebar._card_widgets[entry["id"]]
    assert entry["favorited"] == 0

    cd["star_btn"].invoke()
    assert get_all_entries()[0]["favorited"] == 1
    assert cd["is_fav"] is True
    assert cd["star_btn"].cget("text") == glyph("star_fill")

    cd["star_btn"].invoke()
    assert get_all_entries()[0]["favorited"] == 0
    assert cd["is_fav"] is False
    assert cd["star_btn"].cget("text") == glyph("star_outline")
    assert sidebar.app._st_calls[-1] == (_("toast_fav_off", name="fav 0"), "info")


def test_star_toggle_failure_is_reported_and_keeps_state(sidebar, in_memory_db, tk_root, monkeypatch):
    """写库失败不能静默：给出错误提示，卡片与快照都保持原状态。"""
    import ui.sidebar as sb_mod

    (entry,) = _seed(1, "keep")
    sidebar._refresh_hist()
    tk_root.update()
    cd = sidebar._card_widgets[entry["id"]]
    monkeypatch.setattr(sb_mod, "toggle_favorite", MagicMock(side_effect=RuntimeError("database is locked")))

    cd["star_btn"].invoke()
    assert sidebar.app._st_calls[-1] == (_("toast_fav_failed"), "error")
    assert get_all_entries()[0]["favorited"] == 0
    assert cd["is_fav"] is False
    assert entry["favorited"] == 0
    assert cd["star_btn"].cget("text") == glyph("star_outline")


# ── 原地换色 ──────────────────────────────────────────────────


def _bg(widget) -> str:
    return str(widget.cget("bg"))


def test_selection_recolors_card_frame_and_phrase_button(sidebar, in_memory_db, tk_root):
    entries = _seed(2, "sel")
    sidebar._refresh_hist()
    tk_root.update()
    cd = sidebar._card_widgets[entries[0]["id"]]
    assert _bg(cd["card"]) == C["panel"]

    sidebar._update_sidebar_selection(entries[0]["id"])
    assert _bg(cd["card"]) == C["card_sel"]  # 内层 8px 边圈跟着变
    phrase_btn = next(w for w in cd["star_btn"].master.winfo_children() if w.cget("text") == glyph("save"))
    assert _bg(phrase_btn) == C["card_sel"]

    sidebar._update_sidebar_selection(entries[1]["id"])
    assert _bg(cd["card"]) == C["panel"]


def test_leaving_card_after_favoriting_keeps_favorite_tint(sidebar, in_memory_db, tk_root):
    (entry,) = _seed(1, "tint")
    sidebar._refresh_hist()
    tk_root.update()
    cd = sidebar._card_widgets[entry["id"]]
    card = cd["card"]

    cd["star_btn"].invoke()
    assert _bg(card) == C["card_fav"]
    card.event_generate("<Leave>")
    assert _bg(card) == C["card_fav"]  # 建卡时不是收藏，但离开时不能按旧快照还原


def test_hover_still_highlights_plain_card(sidebar, in_memory_db, tk_root):
    (entry,) = _seed(1, "hover")
    sidebar._refresh_hist()
    tk_root.update()
    card = sidebar._card_widgets[entry["id"]]["card"]

    card.event_generate("<Enter>")
    assert _bg(card) == C["card"]
    card.event_generate("<Leave>")
    assert _bg(card) == C["panel"]
