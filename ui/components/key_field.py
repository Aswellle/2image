"""Credential input row shared by the configuration wizards.

One place for the look and behaviour of every API-key field: a bold label, an
entry set in the ``entry`` well, a show/hide toggle for secrets, and the green
outline that stands in for a focus ring while the field is idle.
"""

from __future__ import annotations

import tkinter as tk

from config.fonts import F
from config.theme import DARK_THEME as C
from ui.icons import glyph, icon_font
from ui.tooltip import attach_tooltip


def idle_outline(well: tk.Frame, entry: tk.Entry) -> None:
    """Green outline at rest; it steps back while the entry has focus."""
    well.config(highlightbackground=C["ok"], highlightthickness=1)
    entry.bind("<FocusIn>", lambda _e: well.config(highlightbackground=C["entry"]), add="+")
    entry.bind("<FocusOut>", lambda _e: well.config(highlightbackground=C["ok"]), add="+")


def _entry(well: tk.Frame, var: tk.StringVar, *, show: str, ipady: int, width: int | None = None) -> tk.Entry:
    stretch = width is None
    entry = tk.Entry(
        well,
        textvariable=var,
        show=show,
        width=width or 0,
        bg=C["entry"],
        fg=C["text"],
        insertbackground="white",
        font=F["input"],
        bd=0,
        relief="flat",
    )
    entry.pack(side="left", fill="x" if stretch else "none", expand=stretch, ipady=ipady, padx=10)
    idle_outline(well, entry)
    return entry


def key_field(
    parent: tk.Misc, label: str, initial: str = "", *, secret: bool = True, padx: int = 24
) -> tuple[tk.StringVar, tk.Entry]:
    """Build a labelled input row and return its ``(variable, entry)``.

    ``secret=False`` keeps the text visible and drops the toggle: an account ID
    or a model name is nothing to hide.
    """
    row = tk.Frame(parent, bg=C["bg"])
    row.pack(fill="x", padx=padx, pady=(8, 0))
    tk.Label(row, text=label, font=F["btn"], bg=C["bg"], fg=C["text"]).pack(anchor="w")
    well = tk.Frame(row, bg=C["entry"])
    well.pack(fill="x", pady=(4, 0))
    var = tk.StringVar(value=initial)
    entry = _entry(well, var, show="*" if secret else "", ipady=8)
    if secret:
        shown = [False]

        def toggle():
            shown[0] = not shown[0]
            entry.config(show="" if shown[0] else "*")
            eye.config(text=glyph("eye_off") if shown[0] else glyph("eye"))

        eye = tk.Button(
            well,
            text=glyph("eye"),
            font=icon_font(11),
            bg=C["entry"],
            fg=C["sub"],
            bd=0,
            padx=8,
            cursor="hand2",
            command=toggle,
        )
        eye.pack(side="right", padx=4)
        attach_tooltip(eye, "tip_toggle_key")
    return var, entry


def inline_entry(parent: tk.Misc, var: tk.StringVar, *, width: int | None = None) -> tk.Entry:
    """A free-text field for a row whose label sits to its left.

    Same well and outline as a key field, one step shorter so it lines up with
    the dropdowns used by the model rows next to it. Without ``width`` the field
    takes the rest of the row; with it the field is that many characters wide
    (a number, say).
    """
    stretch = width is None
    well = tk.Frame(parent, bg=C["entry"])
    well.pack(side="left", fill="x" if stretch else "none", expand=stretch, padx=(6, 0))
    return _entry(well, var, show="", ipady=4, width=width)
