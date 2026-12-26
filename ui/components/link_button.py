"""External-link button used by the configuration wizards.

Every "sign up" / "get a key" / "docs" button opens a page in the browser and
nothing else, so they share one quiet accent style. The primary action of a
wizard (save) is the only green button on screen.
"""

from __future__ import annotations

import tkinter as tk

from config.fonts import F
from config.theme import DARK_THEME as C
from ui.external_link import open_url


def link_button(parent: tk.Misc, text: str, url: str, window: tk.Misc) -> tk.Button:
    """Pack a button that opens ``url`` and return it.

    ``window`` is passed to :func:`open_url` as the parent of the failure
    dialog, so the message stays on top of the wizard the click came from.
    """
    btn = tk.Button(
        parent,
        text=text,
        font=F["body"],
        bg=C["acc"],
        fg="white",
        bd=0,
        padx=12,
        pady=5,
        cursor="hand2",
        command=lambda: open_url(url, window),
    )
    btn.pack(side="left", padx=(0, 8))
    return btn
