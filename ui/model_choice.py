"""Model dropdown helpers shared by the free and paid configuration wizards.

A model ID that is not in the catalog (the user hand-edited config.json to use a
newer official snapshot) stays as the first choice and is written back unchanged:
merely opening the wizard and saving must not reset it to the catalog default.
Every model dropdown is built and resolved through these two functions. Earlier
only some were, and the others silently replaced hand-entered IDs on save.
"""

from __future__ import annotations


def model_choices(models: list[str], names: dict[str, str], current: str) -> tuple[list[str], str]:
    """Build the dropdown labels and the label to show for ``current``."""
    labels = [names.get(m, m) for m in models]
    current = (current or "").strip()
    display = names.get(current, current) if current else (labels[0] if labels else "")
    if display and display not in labels:
        labels.insert(0, display)
    return labels, display


def model_id_from_display(display: str, name_to_id: dict[str, str], default: str) -> str:
    """Map a display label back to its model ID.

    An ID outside the catalog is returned as-is; an empty value falls back to
    ``default``.
    """
    text = (display or "").strip()
    if not text:
        return default
    return name_to_id.get(text, text)
