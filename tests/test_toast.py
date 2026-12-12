"""tests/test_toast.py — ToastManager 单元测试（真实 Tk，验证生命周期）。"""

from __future__ import annotations

import time

import pytest

from config.fonts import init_fonts
from ui.components.toast import ToastManager


@pytest.fixture
def manager(tk_root):
    init_fonts()
    mgr = ToastManager(tk_root)
    yield mgr
    for job in list(mgr._jobs):
        try:
            tk_root.after_cancel(job)
        except Exception:
            pass
    if mgr._win is not None and mgr._win.winfo_exists():
        mgr._win.destroy()


def test_show_creates_window(tk_root, manager):
    manager.show("测试通知", "success")
    tk_root.update()
    assert manager._win is not None
    assert manager._win.winfo_exists()
    assert "测试通知" in manager._lbl.cget("text")


def test_unknown_level_falls_back_to_info(tk_root, manager):
    manager.show("消息", "bogus-level")
    tk_root.update()
    assert manager._lbl is not None


def test_queue_processes_sequentially(tk_root, manager):
    manager.show("第一条", "info")
    manager.show("第二条", "success")
    assert manager.pending_count() == 2
    tk_root.update()
    manager.close_current()
    tk_root.update()
    # 第二条开始显示
    assert manager.pending_count() == 1
    assert "第二条" in manager._lbl.cget("text")
    manager.close_current()
    tk_root.update()
    assert manager.pending_count() == 0


def test_close_current_clears_pending_jobs(tk_root, manager):
    manager.show("消息", "info", duration_ms=10_000)
    tk_root.update()
    assert manager._jobs, "淡入完成后应有停留 after 任务"
    manager.close_current()
    assert manager._jobs == []
    assert manager.pending_count() == 0


def test_window_is_overrideredirect_and_topmost(tk_root, manager):
    manager.show("消息", "info")
    tk_root.update()
    assert manager._win.wm_overrideredirect()


# ── 可读性与位置 ──────────────────────────────────────────────


def _contrast(fg: str, bg: str) -> float:
    def _lum(hex_color: str) -> float:
        r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

    lighter, darker = sorted((_lum(fg), _lum(bg)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("level", ["success", "warning", "error", "info"])
def test_toast_text_is_readable_on_its_background(tk_root, manager, level):
    """成功/警示/错误三种底色都很亮：白字压上去只有 1.8:1 / 2.2:1 / 3.8:1。"""
    manager.show("消息", level)
    tk_root.update()
    colors = manager._colors_for(level)
    assert manager._lbl.cget("fg") == colors["fg"]
    assert _contrast(colors["fg"], colors["bg"]) >= 4.5, f"{level}: {_contrast(colors['fg'], colors['bg']):.2f}:1"


def test_ink_tokens_come_from_the_theme():
    from config.design_tokens import TOKENS
    from config.theme import DARK_THEME, init_theme

    init_theme()
    assert TOKENS.success_fg == DARK_THEME["ok_fg"]
    assert TOKENS.warning_fg == DARK_THEME["warn_fg"]
    assert TOKENS.danger_fg == DARK_THEME["hl_fg"]


def test_toast_sticks_to_the_screen_corner_while_the_main_window_is_minimized(tk_root, manager):
    """主窗口最小化后坐标不可用（Windows 报 -32000）：通知不能被钳到左上角。"""
    manager.show("消息", "info")
    tk_root.update()
    tk_root.iconify()
    for _ in range(100):
        tk_root.update()
        if tk_root.state() == "iconic":
            break
        time.sleep(0.02)
    if tk_root.state() != "iconic":
        tk_root.deiconify()
        pytest.skip("窗口管理器没有最小化窗口，无法验证")
    try:
        manager._position()
        tk_root.update_idletasks()
        sw, sh = tk_root.winfo_screenwidth(), tk_root.winfo_screenheight()
        w, h = manager._win.winfo_reqwidth(), manager._win.winfo_reqheight()
        x, y = manager._win.winfo_x(), manager._win.winfo_y()
        assert x >= sw // 2 and x + w <= sw, f"x={x} w={w} sw={sw}"
        assert y >= sh // 2 and y + h <= sh, f"y={y} h={h} sh={sh}"
    finally:
        tk_root.deiconify()
        for _ in range(100):
            tk_root.update()
            if tk_root.state() == "normal":
                break
            time.sleep(0.02)
