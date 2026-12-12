"""FlowBar：一行放不下时换行，而不是把后排的控件压窄。"""

from __future__ import annotations

import tkinter as tk

from ui.components.flow_bar import FlowBar


def _pump(root, times: int = 6):
    for _ in range(times):
        root.after(15, root.quit)
        root.mainloop()


def _bar_with_buttons(root, labels):
    host = tk.Toplevel(root)
    bar = FlowBar(host, bg="#000000")
    bar.pack(fill="x")
    buttons = [bar.add(tk.Button(bar, text=label), padx=4) for label in labels]
    return host, bar, buttons


def _narrow(root, host, width):
    host.configure(width=width, height=200)
    host.pack_propagate(False)
    _pump(root)


def test_buttons_wrap_when_the_bar_is_too_narrow(tk_root):
    labels = [f"button {index}" for index in range(6)]
    host, bar, buttons = _bar_with_buttons(tk_root, labels)
    try:
        _pump(tk_root)
        needed = sum(b.winfo_reqwidth() + 8 for b in buttons)
        _narrow(tk_root, host, needed + 20)
        assert bar.row_count == 1

        _narrow(tk_root, host, needed // 2 + 10)
        assert bar.row_count >= 2, "宽度放不下时没有换行"
        for button in buttons:
            assert button.winfo_ismapped()
            assert button.winfo_width() == button.winfo_reqwidth(), "按钮被压窄，文字会被截掉"
        rows = {button.pack_info()["in"] for button in buttons}
        assert len(rows) == bar.row_count
        # 行容器与按钮是同级控件：容器必须垫在按钮下面，否则按钮被盖住、看得见尺寸看不见按钮
        stacked = bar.winfo_children()  # 自下而上的层叠顺序
        last_row = max(index for index, child in enumerate(stacked) if isinstance(child, tk.Frame))
        first_button = min(index for index, child in enumerate(stacked) if child in buttons)
        assert last_row < first_button, "行容器叠在按钮之上"
        assert [b.winfo_rooty() for b in buttons] == sorted(b.winfo_rooty() for b in buttons), "换行后顺序应保持"

        _narrow(tk_root, host, needed + 20)
        assert bar.row_count == 1
        rows = [child for child in bar.winfo_children() if isinstance(child, tk.Frame)]
        assert len(rows) == 1, "多余的行容器没有回收"
    finally:
        host.destroy()


def test_first_control_alone_is_never_dropped(tk_root):
    """单个控件比整行还宽时也必须留在界面上。"""
    host, bar, buttons = _bar_with_buttons(tk_root, ["a very long button label that cannot fit", "short"])
    try:
        _pump(tk_root)
        _narrow(tk_root, host, 60)
        assert all(button.winfo_ismapped() for button in buttons)
        assert bar.row_count == 2
    finally:
        host.destroy()
