"""滚轮绑定的作用域：每个窗口的滚轮只属于它自己。

bind_all 是进程级的唯一槽位。统计看板、配置向导和图片对比窗此前都用它
绑滚轮：后打开的窗口冲掉先打开的绑定，任一窗口关闭时又把全局槽位解绑——
先打开的窗口（例如统计看板）的滚轮就此失效，直到关掉重开。
"""

import ast
from pathlib import Path

import pytest

_SEQS = ("<MouseWheel>", "<Button-4>", "<Button-5>")
_UI_DIR = Path(__file__).resolve().parent.parent / "ui"


def test_ui_code_never_registers_process_wide_bindings():
    offenders = []
    for path in sorted(_UI_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
                if name in ("bind_all", "unbind_all"):
                    offenders.append(f"{path.name}:{node.lineno} {name}")
    assert offenders == [], offenders


@pytest.mark.parametrize(
    ("opener", "attr"),
    [("_open_wizard", "_free_wizard"), ("_open_paid_wizard", "_paid_wizard")],
)
def test_wizard_wheel_is_bound_to_its_own_window(app, opener, attr):
    real, _saved = app
    # 模拟另一个窗口占着的全局滚轮绑定：向导不得占用或改写它
    real.root.bind_all("<MouseWheel>", lambda _e: None)
    marker = real.root.bind_all("<MouseWheel>")
    wiz = None
    try:
        getattr(real, opener)()
        wiz = getattr(real, attr)
        wiz.update()

        for seq in _SEQS:
            assert wiz.bind(seq), f"{seq} 应绑定在向导窗口自身，而不是进程级"
        assert real.root.bind_all("<MouseWheel>") == marker
    finally:
        for seq in _SEQS:
            real.root.unbind_all(seq)
        if wiz is not None and wiz.winfo_exists():
            wiz.destroy()
        setattr(real, attr, None)


# ══════════ 滚轮增量换算 ══════════


def test_wheel_steps_carry_small_deltas():
    """高分辨率滚轮/触控板单次增量常小于 120：不足一格的累计到下次。"""
    from ui.components import wheel_steps

    acc = [0.0]
    # delta 为负 = 向下滚 → 视图向下移动一格
    assert wheel_steps(acc, -120) == 1 and acc == [0.0]
    assert wheel_steps(acc, 120) == -1 and acc == [0.0]
    assert wheel_steps(acc, 240) == -2 and acc == [0.0]
    assert [wheel_steps(acc, -40) for _ in range(3)] == [0, 0, 1]
    assert acc == [0.0]
    assert wheel_steps(acc, 30) == 0 and wheel_steps(acc, 30) == 0
    assert acc == [-60.0]  # 余量保留
    assert wheel_steps(acc, -240) == 1 and acc == [60.0]
    assert wheel_steps(acc, 60) == 0 and acc == [0.0]


def test_ui_code_no_longer_truncates_wheel_deltas():
    """按 120 取整的写法在增量小于 120 时恒为 0，页面完全滚不动。"""
    import re

    pattern = re.compile(r"int\(\s*-?\s*\d*\s*\*?\s*\(?\s*[\w.]+\.delta\s*/\s*120")
    offenders = [
        f"{path.name}:{lineno}"
        for path in sorted(_UI_DIR.rglob("*.py"))
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert offenders == [], offenders


def _first_label(widget):
    import tkinter as tk

    for child in widget.winfo_children():
        if isinstance(child, tk.Label):
            return child
        hit = _first_label(child)
        if hit is not None:
            return hit
    return None


def test_queue_wheel_scrolls_when_pointer_is_over_a_job_card(app):
    """队列卡片铺满画布后，滚轮落在卡片上也要能滚（此前只绑了画布）。"""
    import time
    import tkinter as tk

    from ui.queue_panel import QueuePanel

    real, _saved = app
    host = tk.Toplevel(real.root)
    host.geometry("640x260")
    qp = QueuePanel(host, real)
    qp.pack(fill="both", expand=True)
    try:
        for i in range(12):
            qp.add_task(f"job {i}", "1024x1024", [])
        time.sleep(0.1)  # 让 add_task 排队的“滚动到底部”定时器先触发
        host.update()
        qp._cv.yview_moveto(0.0)
        host.update()
        assert qp._cv.yview()[1] < 1.0, "队列应比可视区域高，否则无法验证滚动"
        assert qp._cv.yview()[0] == 0.0

        target = _first_label(qp._widgets[0])
        assert target is not None
        target.event_generate("<MouseWheel>", delta=-120, x=3, y=3)
        host.update()

        assert qp._cv.yview()[0] > 0.0, "滚轮落在队列卡片上时没有滚动"
    finally:
        host.destroy()
