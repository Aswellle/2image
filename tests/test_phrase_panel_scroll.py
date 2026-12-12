"""tests/test_phrase_panel_scroll.py — 词库面板的滚动与分类列表可达性。

· 词条卡片铺满画布后，滚轮在卡片上也必须生效（此前只绑在画布上，
  子控件的事件不会走到父画布的绑定，滚轮几乎只在卡片缝隙里有用）
· 高分辨率滚轮单次增量小于 120，累计到一格再滚
· 自定义分类很多时，下方分类要能滚动到（此前左栏不可滚动，直接被裁掉）
"""

from __future__ import annotations

import time
import tkinter as tk

import pytest

from config.i18n import _
from services import phrase_library as pl

BIG_CATEGORY = "✨ 画质增强"


def _pump(widget, done, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        widget.update()
        if done():
            return True
        time.sleep(0.01)
    widget.update()
    return bool(done())


def _find(widgets, pred):
    for w in widgets:
        try:
            if pred(w):
                return w
        except tk.TclError:
            continue
        hit = _find(w.winfo_children(), pred)
        if hit is not None:
            return hit
    return None


@pytest.fixture
def panel(app):
    real, _saved = app
    real._open_phrase_panel()
    pane = real._phrase_panel
    assert pane is not None
    pane.update()
    yield real, pane
    if pane.winfo_exists():
        pane._on_close()
    real._phrase_panel = None


def _short_window(pane):
    pane.minsize(300, 150)
    pane.geometry("820x230")
    pane.update()


def _chip_label(pane):
    # 词条文字标签：主滚动容器的后代里第一个带词条文本的 Label
    return _find(
        pane._chip_inner.winfo_children(),
        lambda w: isinstance(w, tk.Label) and bool(str(w.cget("text")).strip()),
    )


def test_wheel_scrolls_the_chip_area_when_pointer_is_over_a_card(panel):
    _real, pane = panel
    pane._select_cat(BIG_CATEGORY)
    _short_window(pane)
    cv = pane._chip_cv
    assert cv.yview()[1] < 1.0, "词条区应比可视区域高，否则无法验证滚动"
    lbl = _chip_label(pane)
    assert lbl is not None

    lbl.event_generate("<MouseWheel>", delta=-120, x=3, y=3)
    pane.update()

    assert cv.yview()[0] > 0.0, "滚轮落在词条卡片上时没有滚动"


def test_small_wheel_deltas_add_up_on_the_chip_area(panel):
    _real, pane = panel
    pane._select_cat(BIG_CATEGORY)
    _short_window(pane)
    cv = pane._chip_cv
    lbl = _chip_label(pane)

    lbl.event_generate("<MouseWheel>", delta=-40, x=3, y=3)
    pane.update()
    assert cv.yview()[0] == 0.0
    for _ in range(2):
        lbl.event_generate("<MouseWheel>", delta=-40, x=3, y=3)
    pane.update()

    assert cv.yview()[0] > 0.0


def test_categories_below_the_fold_can_be_scrolled_into_view(panel):
    _real, pane = panel
    for i in range(14):
        assert pl.add_category(f"🧪 分类 {i:02d}")
    pane.refresh()
    pane.update()

    last = _find(
        pane._cat_frame.winfo_children(),
        lambda w: isinstance(w, tk.Button) and str(w.cget("text")) == "🧪 分类 13",
    )
    assert last is not None
    cv = pane._cat_cv
    below = last.winfo_rooty() - (cv.winfo_rooty() + cv.winfo_height())
    assert below > 0, "这组分类应当多到超出左栏可视高度，否则无法验证"

    cv.yview_moveto(1.0)
    assert _pump(pane, lambda: last.winfo_rooty() + last.winfo_height() <= cv.winfo_rooty() + cv.winfo_height() + 1)

    top, total_h = cv.winfo_rooty(), cv.winfo_height()
    assert top <= last.winfo_rooty() and last.winfo_rooty() + last.winfo_height() <= top + total_h + 1


def test_wheel_over_the_category_column_scrolls_categories_not_chips(panel):
    _real, pane = panel
    for i in range(14):
        pl.add_category(f"🧪 分类 {i:02d}")
    pane.refresh()
    pane._select_cat(BIG_CATEGORY)
    _short_window(pane)
    pane.update()
    host = pane._cat_host
    assert pane._cat_cv.yview()[1] < 1.0, "分类列表应可滚动"

    host.event_generate("<MouseWheel>", delta=-120, x=host.winfo_width() // 2, y=host.winfo_height() - 5)
    pane.update()

    assert pane._cat_cv.yview()[0] > 0.0
    assert pane._chip_cv.yview()[0] == 0.0, "指针在左栏时不应滚动右侧词条区"


def test_search_still_matches_builtin_descriptions(panel):
    """回归：词条说明（中英双语）参与搜索。"""
    _real, pane = panel
    pane._sv.set("bokeh")
    assert _pump(pane, lambda: pane._search_after is None and bool(pane._chip_inner.winfo_children()))
    labels = [str(w.cget("text")) for w in _all_labels(pane._chip_inner)]
    assert any("85mm portrait lens" in text for text in labels), labels[:10]
    assert _("empty_no_match_results") not in labels


def _all_labels(widget):
    for child in widget.winfo_children():
        if isinstance(child, tk.Label):
            yield child
        yield from _all_labels(child)
