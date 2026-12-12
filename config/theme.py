"""
config/theme.py — Unified color scheme and design tokens.
All UI modules import from here for global color consistency.

本项目只提供暗色主题（DARK_THEME）。语义令牌（semantic names）
由 config/design_tokens.py 提供并从本模块的主题 dict 派生。
"""

from config.design_tokens import TOKENS, sync_tokens_from_theme


DARK_THEME = {
    # 基础
    "bg": "#1a1a2e",
    "panel": "#16213e",
    "acc": "#0f3460",
    "hl": "#e94560",
    "text": "#eaeaea",
    "sub": "#c0cfe0",
    "entry": "#0d2847",
    "ok": "#4ecca3",
    "warn": "#f0a500",
    "sep": "#2a3a5a",
    # 卡片 / 选中
    "card": "#1e2d4a",
    "card_hl": "#243a60",
    "card_sel": "#1a3a6a",
    "card_fav": "#1a2a1a",
    "empty": "#0d1a2a",
    # 收藏 / 操作
    "star_on": "#f59e0b",
    "keep_bg": "#065f46",
    "dis_bg": "#7f1d1d",
    "purple": "#7c3aed",
    "dpurp": "#6d28d9",
    "gold": "#f59e0b",
    "paid": "#7c3aed",
    # 紫色家族补充（付费/LLM 向导/变体生成的浅字与深填充）
    "purple_soft": "#c4b5fd",
    "purple_deep": "#4c1d95",
    # 深井（预览画布 / 日志 / 变体格等最深一级内嵌表面）
    "inset": "#0a0f1a",
    # 成功底色上的墨绿文字（保留/按压/注册类 CTA）
    "ok_fg": "#0a1a0a",
    # 警示 / 高亮（危险）底色上的深色文字：白字压在这两种亮底色上对比度
    # 只有 2.2:1 和 3.8:1，通知条上的小字读不清
    "warn_fg": "#0a0a14",
    "hl_fg": "#0a0a14",
    # 白字所在的高亮底色（主按钮 / 徽标 / 选中的标签页）：白字压在 hl 上只有
    # 3.8:1，达不到正文要求的 4.5:1；hl 本身继续用作深底上的文字与图标色
    "hl_deep": "#e41b3c",
    # 状态胶囊（成对取用；bad 态底色复用 dis_bg，alt 态文字用 purple_soft）
    "chip_ok_bg": "#064e3b",
    "chip_ok_fg": "#6ee7b7",
    "chip_info_bg": "#1e3a5f",
    "chip_info_fg": "#93c5fd",
    "chip_bad_fg": "#fca5a5",
    "chip_alt_bg": "#312e81",
    # 分隔 / 对比
    "sash": "#2a4a8a",
    "sash_hl": "#4a7adf",
    "cmp_a": "#1d4ed8",
    "cmp_b": "#9f1239",
    "neg_fg": "#f87171",
    "neg_bg": "#2a1018",
    # 辅助
    "guide": "#89b4fa",
    "tb": "#0d1b2a",
    # ── 语义令牌别名（UIUX §34/§68：新代码用语义名，旧键保持兼容）──
    "surface": "#1a1a2e",
    "surface_raised": "#16213e",
    "surface_hover": "#243a60",
    "surface_selected": "#1a3a6a",
    "accent": "#0f3460",
    "accent_hover": "#1a4a7f",
    "success": "#4ecca3",
    "danger": "#e94560",
    "warning": "#f0a500",
    "divider": "#2a3a5a",
    "text_primary": "#eaeaea",
    "text_secondary": "#c0cfe0",
    "text_muted": "#8a9aba",
    "text_inverse": "#ffffff",
    "surface_disabled": "#334155",
    "text_disabled": "#94a3b8",
}

# ── 标签色彩 ──────────────────────────────────────────────────
TAG_PALETTE = [
    "#7c3aed",
    "#0f6460",
    "#92400e",
    "#1e40af",
    "#9f1239",
    "#065f46",
    "#0369a1",
    "#4a1d96",
]


def tag_color(tag: str) -> str:
    """确定性标签颜色（hash → palette）。使用 md5 避免字符顺序碰撞。"""
    import hashlib

    h = int(hashlib.md5(tag.encode()).hexdigest(), 16)
    return TAG_PALETTE[h % len(TAG_PALETTE)]


# ─── Theme infrastructure（暗色单主题）────────────────────────
# 项目决定只保留暗色模式：无运行时切换，C 即 DARK_THEME 本体。

C = DARK_THEME


def init_theme(cfg: dict | None = None) -> None:
    """初始化令牌同步（保留入口以兼容既有调用方；cfg 兼容旧配置键）。"""
    sync_tokens_from_theme(TOKENS, DARK_THEME)


# 模块加载即完成令牌初始同步（TOKENS 从主题 dict 派生）
sync_tokens_from_theme(TOKENS, DARK_THEME)
