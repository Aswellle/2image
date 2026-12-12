"""
config/design_tokens.py — Semantic design tokens
─────────────────────────────────────────────────
Central design system with semantic color names, spacing,
typography scale, and component states.  Replaces hardcoded
colors throughout the UI files.

Usage::

    from config.design_tokens import TOKENS
    label.config(bg=TOKENS["surface_panel"], fg=TOKENS["text_primary"])
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class DesignTokens:
    """Semantic design token system."""

    # Surface hierarchy（默认值与 DARK_THEME 同步；theme.py 导入时覆盖）
    surface_app: str = "#1a1a2e"
    surface_panel: str = "#16213e"
    surface_elevated: str = "#1e2d4a"
    surface_overlay: str = "#243a60"

    # Text colors
    text_primary: str = "#eaeaea"
    text_secondary: str = "#c0cfe0"
    text_muted: str = "#8a9aba"
    text_inverse: str = "#ffffff"

    # Accent & state
    accent: str = "#0f3460"
    accent_hover: str = "#1a4a7f"
    highlight: str = "#e94560"

    # Semantic colors
    success: str = "#4ecca3"
    warning: str = "#f0a500"
    danger: str = "#e94560"
    info: str = "#4a90d9"

    # Text placed on the bright semantic backgrounds (white does not reach
    # a readable contrast on success / warning / danger)
    success_fg: str = "#0a1a0a"
    warning_fg: str = "#0a0a14"
    danger_fg: str = "#0a0a14"

    # Borders & dividers
    border_subtle: str = "#2a3a5a"
    border_focus: str = "#4a7adf"

    # Spacing scale (px)
    space_xs: int = 4
    space_sm: int = 8
    space_md: int = 12
    space_lg: int = 16
    space_xl: int = 24
    space_2xl: int = 32

    # Border radius
    radius_sm: int = 4
    radius_md: int = 8
    radius_lg: int = 12
    radius_round: int = 9999

    # Typography
    font_family: str = "Microsoft YaHei"
    font_family_mono: str = "Consolas"
    font_size_xs: int = 10
    font_size_sm: int = 11
    font_size_md: int = 13
    font_size_lg: int = 16
    font_size_xl: int = 20
    font_size_2xl: int = 28

    # Shadows (tkinter doesn't support real shadows, but we can use for canvas)
    shadow_color: str = "#000000"

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


# 应用令牌实例（暗色单主题；theme.py 完成从 DARK_THEME 的派生同步）
TOKENS = DesignTokens()


# ─── Theme derivation ─────────────────────────────────────────────
# 令牌颜色一律从 theme.py 的主题 dict 派生（单一事实来源）。
# theme.py 在模块底部与 init_theme() 中调用 sync_tokens_from_theme()
# 完成同步——TOKENS 原地更新字段，因此已 import TOKENS 的组件
# 引用始终有效，无需重建。

# 主题 dict 键 → DesignTokens 字段名
_THEME_KEY_MAP = {
    "bg": "surface_app",
    "panel": "surface_panel",
    "card": "surface_elevated",
    "card_hl": "surface_overlay",
    "text": "text_primary",
    "sub": "text_secondary",
    "text_muted": "text_muted",
    "text_inverse": "text_inverse",
    "acc": "accent",
    "accent_hover": "accent_hover",
    "hl": "highlight",
    "ok": "success",
    "warn": "warning",
    "danger": "danger",
    "ok_fg": "success_fg",
    "warn_fg": "warning_fg",
    "hl_fg": "danger_fg",
    "sep": "border_subtle",
    "sash_hl": "border_focus",
}

# 与颜色无关、双主题共享的固定字段（不从主题派生）
_FIXED_FIELDS = (
    "info",
    "shadow_color",
    "space_xs",
    "space_sm",
    "space_md",
    "space_lg",
    "space_xl",
    "space_2xl",
    "radius_sm",
    "radius_md",
    "radius_lg",
    "radius_round",
    "font_family",
    "font_family_mono",
    "font_size_xs",
    "font_size_sm",
    "font_size_md",
    "font_size_lg",
    "font_size_xl",
    "font_size_2xl",
)


def sync_tokens_from_theme(tokens: DesignTokens, theme: dict) -> None:
    """把主题 dict 的颜色写入 tokens 实例（原地，引用保持有效）。"""
    for theme_key, field in _THEME_KEY_MAP.items():
        if theme_key in theme:
            setattr(tokens, field, theme[theme_key])


def derive_tokens_from_theme(theme: dict) -> DesignTokens:
    """由主题 dict 生成一份新的 DesignTokens 实例。"""
    t = DesignTokens()
    sync_tokens_from_theme(t, theme)
    return t


# ─── Button state helpers ─────────────────────────────────────────


def button_colors(state: str = "normal", variant: str = "primary") -> dict:
    """
    Get button colors for a given state and variant.

    States: normal, hover, pressed, disabled, loading
    Variants: primary, secondary, ghost, danger
    """
    if variant == "primary":
        return {
            "normal": {"bg": TOKENS.accent, "fg": TOKENS.text_primary},
            "hover": {"bg": TOKENS.accent_hover, "fg": TOKENS.text_primary},
            "pressed": {"bg": TOKENS.highlight, "fg": TOKENS.text_primary},
            "disabled": {"bg": TOKENS.surface_elevated, "fg": TOKENS.text_muted},
            "loading": {"bg": TOKENS.accent, "fg": TOKENS.text_muted},
        }.get(state, {"bg": TOKENS.accent, "fg": TOKENS.text_primary})

    if variant == "secondary":
        return {
            "normal": {"bg": TOKENS.surface_elevated, "fg": TOKENS.text_primary},
            "hover": {"bg": TOKENS.border_subtle, "fg": TOKENS.text_primary},
            "pressed": {"bg": TOKENS.accent, "fg": TOKENS.text_primary},
            "disabled": {"bg": TOKENS.surface_panel, "fg": TOKENS.text_muted},
        }.get(state, {"bg": TOKENS.surface_elevated, "fg": TOKENS.text_primary})

    if variant == "danger":
        return {
            "normal": {"bg": TOKENS.danger, "fg": TOKENS.text_primary},
            "hover": {"bg": TOKENS.highlight, "fg": TOKENS.text_primary},
            "pressed": {"bg": TOKENS.highlight, "fg": TOKENS.text_inverse},
            "disabled": {"bg": TOKENS.surface_elevated, "fg": TOKENS.text_muted},
        }.get(state, {"bg": TOKENS.danger, "fg": TOKENS.text_primary})

    # ghost
    return {
        "normal": {"bg": "transparent", "fg": TOKENS.text_primary},
        "hover": {"bg": TOKENS.surface_elevated, "fg": TOKENS.text_primary},
        "pressed": {"bg": TOKENS.accent, "fg": TOKENS.text_primary},
        "disabled": {"bg": "transparent", "fg": TOKENS.text_muted},
    }.get(state, {"bg": "transparent", "fg": TOKENS.text_primary})


def status_pill_colors(state: str = "info") -> dict:
    """Get status pill colors: info, success, warning, danger."""
    return {
        "info": {"bg": TOKENS.info, "fg": TOKENS.text_inverse},
        "success": {"bg": TOKENS.success, "fg": TOKENS.text_inverse},
        "warning": {"bg": TOKENS.warning, "fg": TOKENS.text_inverse},
        "danger": {"bg": TOKENS.danger, "fg": TOKENS.text_inverse},
    }.get(state, {"bg": TOKENS.info, "fg": TOKENS.text_inverse})
