"""
ui/error_text.py — shared error → user-facing text mapping.

The status bar (App._err), the variant grid cells and the queue rows all
use the same ``error code → message key`` table, so no caller has to guess
from message substrings or exception class names. Pure text layer: it
builds no windows and sends no requests.
"""

from __future__ import annotations

from config.i18n import _
from services.generation.errors import ProviderError

# ProviderError.code → message key. Codes missing here (e.g. not_configured)
# carry their own user-facing setup guidance and are shown verbatim.
CODE_MSG_KEYS = {
    "auth_failed": "err_api_key",
    "quota_exhausted": "err_balance",
    "rate_limited": "err_rate_limit",
    "policy_rejected": "err_policy",
    "invalid_request": "err_invalid_request",
    "invalid_response": "err_invalid_response",
    "transient": "err_connection",
    "payload_too_large": "err_invalid_response",
}


def short_error_text(err: BaseException | str) -> str:
    """Return one localized sentence describing ``err``.

    ProviderError is described by its error code; not_configured carries
    user-facing setup guidance and is shown verbatim when non-empty. Any
    other exception is returned as ``str(err)``. Small widgets (variant
    cells, queue rows) should display this instead of class names such as
    ``ProviderAuthError: ...`` that carry no meaning for the user; the
    technical detail belongs in the debug log.
    """
    if isinstance(err, ProviderError):
        key = CODE_MSG_KEYS.get(err.code)
        if key:
            return _(key)
        if err.code == "not_configured" and str(err):
            return str(err)
    return str(err)
