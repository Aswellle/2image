"""Model dropdown helpers shared by the free and paid configuration wizards.

A model ID that is not in the catalog (the user hand-edited config.json to use a
newer official snapshot) stays as the first choice and is written back unchanged:
merely opening the wizard and saving must not reset it to the catalog default.
Every model dropdown is built and resolved through these two functions. Earlier
only some were, and the others silently replaced hand-entered IDs on save.

The catalog names are language-neutral official names — providers also write them
to history and the log — so the only localized piece is the "Recommended" marker
that ``model_choices`` appends to the family's default model.
"""

from __future__ import annotations

from config.i18n import STRINGS, _

MARKER_KEY = "model_recommended_marker"


def _markers() -> tuple[str, ...]:
    """Both locales' markers, current language first.

    A wizard can outlive a language switch: the labels were built in one language
    and the save may happen in another, so either marker has to be stripped.
    """
    entries = STRINGS.get(MARKER_KEY, {})
    ordered = [_(MARKER_KEY), *entries.values()]
    return tuple(dict.fromkeys(marker for marker in ordered if marker))


def model_choices(
    models: list[str], names: dict[str, str], current: str, default: str | None = None
) -> tuple[list[str], str]:
    """Build the dropdown labels and the label to show for ``current``.

    ``default`` is the family's default model ID: its label wears the localized
    recommended marker so the dropdown still says which model to pick. Dropdowns
    that are not model families (quality levels) pass nothing.
    """
    marker = _(MARKER_KEY)
    labels = [names.get(m, m) + (marker if m == default else "") for m in models]
    current = (current or "").strip()
    if current:
        display = names.get(current, current) + (marker if current == default else "")
    else:
        display = labels[0] if labels else ""
    if display and display not in labels:
        labels.insert(0, display)
    return labels, display


def model_id_from_display(display: str, name_to_id: dict[str, str], default: str) -> str:
    """Map a display label back to its model ID.

    The recommended marker is not part of the catalog name, so it is stripped
    before the lookup. An ID outside the catalog is returned as-is; an empty
    value falls back to ``default``.
    """
    text = (display or "").strip()
    if not text:
        return default
    hit = name_to_id.get(text)
    if hit is None:
        for marker in _markers():
            if text.endswith(marker):
                hit = name_to_id.get(text[: -len(marker)])
                if hit is not None:
                    break
    return hit if hit is not None else text
