"""Open a page in the user's browser, and say so when that is impossible.

``webbrowser.open`` returns False when no browser is registered, and the
Windows backend raises OSError when the http association is broken. Neither
used to reach the user: clicking "register" or "get a key" simply did nothing.
"""

from __future__ import annotations

import webbrowser
from tkinter import messagebox

from config.i18n import _


def open_url(url: str, parent=None) -> bool:
    """Open ``url`` in the default browser; warn next to ``parent`` when it cannot."""
    try:
        opened = bool(webbrowser.open(url))
    except OSError:  # Windows: os.startfile with a broken or missing http association
        opened = False
    if not opened:
        messagebox.showwarning(_("dlg_tip"), _("link_open_failed", url=url), parent=parent)
    return opened
