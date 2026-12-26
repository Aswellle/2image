"""Labelled dropdown rows used by the configuration wizards."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from config.fonts import F
from config.theme import DARK_THEME as C
from ui.components.dropdown import widen_popdown

# 放得下目录里最长的模型名（「GPT-Image 2.6 Sunburst (细节精修·推荐)」约 38 列）
MODEL_WIDTH = 40
CHOICE_WIDTH = 12


def add_dropdown(
    row: tk.Misc, label: str, values: list[str], current: str, *, width: int = MODEL_WIDTH, gap: int = 0
) -> tuple[tk.StringVar, ttk.Combobox]:
    """Append ``label + readonly dropdown`` to ``row`` and return ``(variable, box)``.

    ``values`` are the labels to show and ``current`` the label to select;
    mapping labels back to stored values is the caller's job (ui.model_choice).
    """
    tk.Label(row, text=label, font=F["body"], bg=C["bg"], fg=C["sub"]).pack(side="left")
    var = tk.StringVar(value=current)
    box = ttk.Combobox(row, textvariable=var, width=width, state="readonly", values=values, postcommand=widen_popdown)
    box.pack(side="left", padx=(6, gap))
    return var, box


def dropdown_row(
    parent: tk.Misc,
    label: str,
    values: list[str],
    current: str,
    *,
    width: int = MODEL_WIDTH,
    gap: int = 0,
    padx: int = 24,
) -> tuple[tk.StringVar, ttk.Combobox]:
    """A fresh row holding one labelled dropdown; ``box.master`` is the row."""
    row = tk.Frame(parent, bg=C["bg"])
    row.pack(fill="x", padx=padx, pady=(8, 0))
    return add_dropdown(row, label, values, current, width=width, gap=gap)
