"""Building blocks shared by the three configuration wizards.

The free, paid and prompt-model wizards are assembled from the same parts — a
coloured header bar, a scrollable body, numbered section headers, info cards,
hints and a bottom action bar — so they read as one family. Each wizard used to
carry its own copy of these helpers and the copies drifted (different title
sizes, emoji instead of numbers, dimmer cards); this module is the single copy.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from config.fonts import F
from config.theme import DARK_THEME as C
from ui.components import bind_follower_wrap, bind_wraplength, wheel_steps

# Left and right page margin, identical in every wizard
PADX = 24


def header_bar(window: tk.Toplevel, title: str, subtitle: str, *, bg: str, subtitle_fg: str) -> None:
    """Coloured title bar; only the colours differ between wizards.

    The subtitle takes the whole row under the title and wraps with the
    window — side by side the pair overflows a narrow window at high DPI.
    """
    hdr = tk.Frame(window, bg=bg)
    hdr.pack(fill="x")
    tk.Label(hdr, text=title, font=F["title"], bg=bg, fg="white").pack(anchor="w", padx=20, pady=(14, 2))
    sub = tk.Label(hdr, text=subtitle, font=F["body"], bg=bg, fg=subtitle_fg, anchor="w", justify="left")
    sub.pack(fill="x", padx=20, pady=(0, 10))
    bind_wraplength(hdr, [sub], padx_total=40, floor=200)


def action_bar(
    window: tk.Toplevel,
    primary_text: str,
    primary_command: Callable[[], None],
    secondary_text: str,
    secondary_command: Callable[[], None],
) -> tk.Frame:
    """Bar pinned to the bottom with the save action and a quiet way out.

    Returns the bar so the caller can add more widgets to it (a status label).
    """
    bar = tk.Frame(window, bg=C["panel"])
    bar.pack(fill="x", side="bottom")
    tk.Button(
        bar,
        text=primary_text,
        font=F["h2"],
        bg=C["ok"],
        fg=C["ok_fg"],
        bd=0,
        padx=24,
        pady=10,
        cursor="hand2",
        command=primary_command,
    ).pack(side="right", padx=20, pady=12)
    tk.Button(
        bar,
        text=secondary_text,
        font=F["body"],
        bg=C["panel"],
        fg=C["sub"],
        bd=0,
        padx=16,
        pady=10,
        cursor="hand2",
        command=secondary_command,
    ).pack(side="right", pady=12)
    return bar


def scroll_area(window: tk.Toplevel) -> tuple[tk.Canvas, tk.Frame]:
    """Scrollable body; returns ``(canvas, content frame)``.

    The wheel is bound on the window itself: ``bind_all`` is a single
    process-wide slot, and using it here would wipe the binding of whichever
    other window (stats dashboard, compare picker) is open.
    """
    host = tk.Frame(window, bg=C["bg"])
    host.pack(fill="both", expand=True)
    canvas = tk.Canvas(host, bg=C["bg"], bd=0, highlightthickness=0)
    vsb = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    content = tk.Frame(canvas, bg=C["bg"])
    slot = canvas.create_window((0, 0), window=content, anchor="nw")
    content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfig(slot, width=e.width))

    def _alive() -> bool:
        return not getattr(window, "_closing", False)

    acc = [0.0]  # 滚轮不足一格的增量累计器

    def _wheel(event):
        if not _alive():
            return
        try:
            steps = wheel_steps(acc, event.delta)
            if steps:
                canvas.yview_scroll(steps, "units")
        except tk.TclError:
            pass

    def _step(units: int):
        def _handler(_event):
            if not _alive():
                return
            try:
                canvas.yview_scroll(units, "units")
            except tk.TclError:
                pass

        return _handler

    window.bind("<MouseWheel>", _wheel)
    window.bind("<Button-4>", _step(-1))
    window.bind("<Button-5>", _step(1))
    return canvas, content


def section_header(parent: tk.Misc, num: str | None, title: str, tag: str, tag_color: str, padx: int = PADX) -> None:
    """Numbered provider header on one row; ``num=None`` for a settings section."""
    row = tk.Frame(parent, bg=C["bg"])
    row.pack(fill="x", padx=padx, pady=(16, 4))
    leaders = []
    if num is not None:
        badge = tk.Label(row, text=f" {num} ", font=F["btn"], bg=C["hl_deep"], fg="white")
        badge.pack(side="left")
        leaders.append(badge)
        title = f"  {title}"
    title_lbl = tk.Label(row, text=title, font=F["h1"], bg=C["bg"], fg=C["text"])
    title_lbl.pack(side="left")
    tag_lbl = tk.Label(row, text=f"  {tag}", font=F["body"], bg=C["bg"], fg=tag_color, anchor="w", justify="left")
    tag_lbl.pack(side="left")
    # English tags are longer: without a wrap binding they run past the right edge
    bind_follower_wrap(row, tag_lbl, [*leaders, title_lbl], extra=28)


def info_card(parent: tk.Misc, lines: list[str], padx: int = PADX) -> None:
    """Card holding the bullet lines that describe a provider."""
    card = tk.Frame(parent, bg=C["card"], highlightbackground=C["sep"], highlightthickness=1)
    card.pack(fill="x", padx=padx, pady=(4, 0))
    labels = []
    for line in lines:
        lbl = tk.Label(card, text=line, font=F["body"], bg=C["card"], fg=C["sub"], anchor="w", justify="left")
        lbl.pack(fill="x", anchor="w", padx=16, pady=2)
        labels.append(lbl)
    bind_wraplength(card, labels)
    # Bottom spacer: it must name the card colour, or Tk paints it as a white strip
    tk.Label(card, text="", bg=card.cget("bg")).pack(pady=2)


def hint(parent: tk.Misc, text: str, padx: int = PADX) -> None:
    """Italic "how to get the key" line under a provider's buttons."""
    # 换行宽度跟随内容区宽度（写死的 740 在窄窗口下比内容区还宽，行尾被裁）。
    # 每条提示各用自己的容器做绑定——同一路径上挂多个 <Configure> 会互相覆盖
    # （内容区自身的绑定负责滚动区域）
    box = tk.Frame(parent, bg=C["bg"])
    box.pack(fill="x", padx=padx, pady=(6, 0))
    lbl = tk.Label(box, text=text, font=F["body_i"], bg=C["bg"], fg=C["warn"], justify="left", anchor="w")
    lbl.pack(fill="x")
    bind_wraplength(box, [lbl], padx_total=0)


def divider(parent: tk.Misc) -> None:
    tk.Frame(parent, bg=C["sep"], height=1).pack(fill="x", padx=PADX, pady=12)
