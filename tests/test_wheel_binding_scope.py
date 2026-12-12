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
