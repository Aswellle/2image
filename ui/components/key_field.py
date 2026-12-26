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
    entry = tk.Entry(
        well,
        textvariable=var,
        show="*" if secret else "",
        bg=C["entry"],
        fg=C["text"],
        insertbackground="white",
        font=F["input"],
        bd=0,
        relief="flat",
    )
    entry.pack(side="left", fill="x", expand=True, ipady=8, padx=10)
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
    # Green outline at rest; it steps back while the entry has focus
    well.config(highlightbackground=C["ok"], highlightthickness=1)
    entry.bind("<FocusIn>", lambda _e: well.config(highlightbackground=C["entry"]), add="+")
    entry.bind("<FocusOut>", lambda _e: well.config(highlightbackground=C["ok"]), add="+")
    return var, entry
