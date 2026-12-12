"""A row of controls that wraps onto another row when the bar is too narrow.

pack serves the controls that were packed first and squeezes the rest once the
row is narrower than their combined width, so with longer labels (English, a high
DPI scale, a narrow window) the last buttons lose the end of their text. The
controls keep the bar as their Tk parent; only the row frame they are packed in
changes.
"""

from __future__ import annotations

import tkinter as tk
from typing import TypeVar

Widget = TypeVar("Widget", bound=tk.Widget)


def _width(value) -> int:
    """Total horizontal padding of a ``padx`` pack option."""
    if isinstance(value, (tuple, list)):
        return int(value[0]) + int(value[1])
    return 2 * int(value)


class FlowBar(tk.Frame):
    def __init__(self, parent: tk.Misc, **kwargs) -> None:
        super().__init__(parent, **kwargs)
        self._items: list[tuple[tk.Widget, dict]] = []
        self._rows: list[tk.Frame] = []
        self._layout: tuple[int, ...] = ()
        self.bind("<Configure>", self._on_configure, add="+")

    def add(self, widget: Widget, **pack_options) -> Widget:
        """Register a control. ``side`` is always left; the other options go to pack."""
        self._items.append((widget, pack_options))
        try:
            self.after_idle(self.reflow)  # the bar may already be laid out
        except tk.TclError:
            pass
        return widget

    @property
    def row_count(self) -> int:
        return max(self._layout, default=-1) + 1

    def _on_configure(self, event) -> None:
        if event.widget is self:
            self.reflow()

    def reflow(self) -> None:
        """Spread the controls over as many rows as the current width needs."""
        width = self.winfo_width()
        if not self._items or width <= 1:
            return
        layout: list[int] = []
        used = 0
        for widget, options in self._items:
            need = widget.winfo_reqwidth() + _width(options.get("padx", 0))
            if used and used + need > width:
                layout.append(layout[-1] + 1 if layout else 0)
                used = 0
            else:
                layout.append(layout[-1] if layout else 0)
            used += need
        state = tuple(layout)
        if state == self._layout:
            return
        self._layout = state
        for widget, _options in self._items:
            widget.pack_forget()
        for row in self._rows:
            row.pack_forget()
        while len(self._rows) <= state[-1]:
            row = tk.Frame(self, bg=str(self.cget("bg")))
            # The controls are siblings of the row frames (their Tk parent is the bar),
            # and a frame created after them stacks on top and hides them.
            row.lower()
            self._rows.append(row)
        for row_index, row in enumerate(self._rows):
            row.pack(side="top", fill="x")
        for (widget, options), row_index in zip(self._items, state):
            widget.pack(in_=self._rows[row_index], side="left", **options)
        for row in self._rows[state[-1] + 1 :]:
            row.destroy()
        del self._rows[state[-1] + 1 :]
