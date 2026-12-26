"""
ui/wizard_llm.py — key setup for the model behind the prompt wizard.

Separate from the image-key wizards (wizard_free / wizard_paid): this one
configures the LLM that turns a rough idea into an image prompt.

Two routes (see services/prompt_assistant.py):
  1. SiliconFlow auto — tries the models in _SF_MODELS in order and reuses
     sf_key, the same key the image side uses
  2. DeepSeek official API — the explicit Flash / Pro presets; deepseek_key only

The window is assembled from ui/components/wizard_kit.py like the other two
wizards. The status banner at the top is live: it re-checks the selected preset
against the keys currently typed in, so it never says "ready" for a preset whose
key is missing.
"""

import tkinter as tk
from tkinter import messagebox
from typing import Callable

from config.fonts import F
from config.i18n import _
from config.settings import save_config
from config.theme import DARK_THEME as C
from config.ui_geometry import fit_to_workarea, scaled
from services.prompt_assistant import (
    _DEEPSEEK_PRESET_MODELS,
    _SF_MODEL_LABELS,
    _SF_MODELS,
    missing_llm_key,
    normalize_preset,
)
from ui.components import bind_follower_wrap, bind_wraplength
from ui.components.key_field import key_field
from ui.components.link_button import link_button
from ui.components.wizard_kit import (
    PADX,
    action_bar,
    divider,
    header_bar,
    hint,
    info_card,
    scroll_area,
    section_header,
)

# ── 硅基流动候选模型 ──────────────────────────────────────────────
# 顺序与展示名取自 services.prompt_assistant 的降级链（那边增删模型，这里
# 跟着变），这里只补每个模型的说明文案键；链上新增模型而还没有专属说明时
# 回落到通用文案
_SF_INFO_KEYS = {
    "deepseek-ai/DeepSeek-V3.2": "llm_info_sf_1",
    "deepseek-ai/DeepSeek-V3.1-Terminus": "llm_info_sf_2",
    "Qwen/Qwen3-8B": "llm_info_sf_3",
}
# 日志用的展示名带奖牌后缀（“DeepSeek-V3.2 🥇”）；界面清单按顺序就能看出优先级，
# 等宽字体里的奖牌只是一个方块，去掉
_SF_MODELS_INFO = [
    (_SF_MODEL_LABELS.get(model, model).rstrip(" 🥇"), _SF_INFO_KEYS.get(model, "llm_info_sf_other"))
    for model in _SF_MODELS
]

# ── DeepSeek 官方 API 的预设（说明文案存键名，渲染时经 _() 按当前语言解析）──
_DEEPSEEK_PRESETS_INFO = [
    ("deepseek_flash", "wizard_llm_preset_flash_title", "llm_info_ds_flash"),
    ("deepseek_pro", "wizard_llm_preset_pro_title", "llm_info_ds_pro"),
]


class LLMWizard(tk.Toplevel):
    """Key setup window for the prompt model (modal)."""

    def __init__(self, parent: tk.Tk, cfg: dict, on_save: Callable[[dict], None]):
        super().__init__(parent)
        self.transient(parent)  # 模态归属主窗：grab 期间点击外部不会推到主窗后面
        self.cfg = cfg.copy()
        self.on_save = on_save
        self._closing = False
        self._dirty = False

        self.title(_("wizard_llm_title"))
        self.configure(bg=C["bg"])
        self.resizable(True, True)
        self.minsize(scaled(self, 640), scaled(self, 520))
        self.grab_set()
        self.focus_set()

        # 窗口几何按缩放系数放大并钳制屏幕
        self.update_idletasks()
        w, h = fit_to_workarea(self, scaled(self, 780), scaled(self, 700))
        x = parent.winfo_x() + (parent.winfo_width() - w) // 2
        y = parent.winfo_y() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())

        self._build()
        for v in (self.sf_var, self.deepseek_var, self.preset_var):
            v.trace("w", lambda *_: setattr(self, "_dirty", True))

    # ──────────────────────────────────────────────────────────────
    #   关闭
    # ──────────────────────────────────────────────────────────────
    def _on_close(self):
        if self._closing:
            return
        if self._dirty and not self._closing:
            if not messagebox.askyesno(
                _("wz_close_title"), _("wz_close_msg"), parent=self, icon="warning", default=messagebox.NO
            ):
                return
        self._closing = True
        # 滚轮绑定挂在窗口自身（见 wizard_kit.scroll_area），随窗口销毁自动失效，无需解绑
        self.destroy()

    # ──────────────────────────────────────────────────────────────
    #   构建界面
    # ──────────────────────────────────────────────────────────────
    def _build(self):
        PX = PADX
        # 深紫标题栏：与免费（蓝）、付费（紫）两个生图向导区分
        header_bar(
            self,
            _("wizard_llm_title"),
            _("wizard_llm_header_subtitle"),
            bg=C["purple_deep"],
            subtitle_fg=C["purple_soft"],
        )
        bar = action_bar(self, _("wizard_llm_btn_save_close"), self._save, _("wizard_llm_btn_later"), self._on_close)
        self._status_lbl = tk.Label(bar, text="", font=F["body"], bg=C["panel"], fg=C["ok"])
        self._status_lbl.pack(side="left", padx=16, pady=12)
        _canvas, inner = scroll_area(self)

        # ── 顶部状态条：所选预设现在能不能用（见 _refresh_status_banner）────
        self._banner = tk.Frame(inner, bg=C["chip_ok_bg"])
        self._banner.pack(fill="x", padx=PX, pady=(16, 4))
        self._banner_lbl = tk.Label(
            self._banner, text="", font=F["body_b"], anchor="w", justify="left", padx=12, pady=8
        )
        self._banner_lbl.pack(fill="x")
        # 英文状态文案更长，绑定换行宽度防止右缘裁切
        bind_wraplength(self._banner, [self._banner_lbl], padx_total=24, floor=280)

        # ── 预设（设置项，不占接口编号）────────────────────────────
        section_header(inner, None, _("wizard_llm_preset_section_title"), _("wizard_llm_preset_section_sub"), C["sub"])
        preset_card = tk.Frame(inner, bg=C["card"], highlightbackground=C["purple"], highlightthickness=1)
        preset_card.pack(fill="x", padx=PX, pady=(4, 0))
        self.preset_var = tk.StringVar(value=normalize_preset(self.cfg.get("prompt_llm_preset")))
        self._preset_cards = {}

        presets = [
            ("siliconflow_auto", _("wizard_llm_preset_auto_title"), _("wizard_llm_preset_auto_desc"), C["ok"]),
            *[(key, _(name), _(desc), C["purple_soft"]) for key, name, desc in _DEEPSEEK_PRESETS_INFO],
        ]

        def _select_preset(key):
            self.preset_var.set(key)

        for key, title, desc, accent in presets:
            card = tk.Frame(
                preset_card, bg=C["card"], highlightbackground=C["sep"], highlightthickness=1, cursor="hand2"
            )
            card.pack(fill="x", padx=12, pady=4)
            indicator = tk.Label(card, text="○", font=F["h2"], bg=C["card"], fg=C["text_muted"], cursor="hand2")
            indicator.pack(side="left", padx=(12, 8), pady=9)
            text_f = tk.Frame(card, bg=C["card"], cursor="hand2")
            # 徽标先于文本区 pack：空间不足时最后 pack 的子项被裁，
            # 徽标是固定宽度必须先占位，文本区吃剩余宽度自行折行
            badge = tk.Label(
                card,
                text=_("wizard_llm_click_select"),
                font=F["small_b"],
                bg=C["card"],
                fg=C["text_muted"],
                cursor="hand2",
            )
            badge.pack(side="right", padx=12)
            text_f.pack(side="left", fill="x", expand=True, pady=7)
            title_lbl = tk.Label(
                text_f, text=title, font=F["body_b"], bg=C["card"], fg=accent, anchor="w", cursor="hand2"
            )
            title_lbl.pack(fill="x")
            desc_lbl = tk.Label(
                text_f,
                text=desc,
                font=F["small"],
                bg=C["card"],
                fg=C["sub"],
                anchor="w",
                justify="left",
                cursor="hand2",
            )
            desc_lbl.pack(fill="x", pady=(2, 0))
            # 描述换行绑定到文本区实际宽度：英文预设说明更长，不绑定
            # 会把右侧「点击选择」徽标顶出卡片边缘
            text_f.bind(
                "<Configure>",
                lambda e, lbl=title_lbl, d=desc_lbl: (
                    lbl.config(wraplength=max(120, e.width - 4)),
                    d.config(wraplength=max(120, e.width - 4)),
                ),
            )
            self._preset_cards[key] = (card, indicator, text_f, title_lbl, desc_lbl, badge, accent)
            for widget in (card, indicator, text_f, title_lbl, desc_lbl, badge):
                widget.bind("<Button-1>", lambda _e, k=key: _select_preset(k))
        tk.Label(preset_card, text="", bg=preset_card.cget("bg")).pack(pady=4)

        # ════════════════════════════════════════════════════════
        #   1. 硅基流动（推荐）：Key 与生图共用
        # ════════════════════════════════════════════════════════
        section_header(inner, "1", _("wizard_llm_sf_section_title"), _("wizard_llm_sf_section_sub"), C["ok"])
        info_card(
            inner,
            [
                _("wizard_llm_sf_info_1"),
                _("wizard_llm_sf_info_2"),
                _("wizard_llm_sf_info_3"),
            ],
        )

        # 候选模型清单：顺序即调用优先级，取自 services.prompt_assistant 的降级链
        model_f = tk.Frame(inner, bg=C["card"], highlightbackground=C["purple"], highlightthickness=1)
        model_f.pack(fill="x", padx=PX, pady=(8, 0))
        tk.Label(
            model_f, text=_("wizard_llm_model_priority_label"), font=F["body_b"], bg=C["card"], fg=C["purple_soft"]
        ).pack(anchor="w", padx=12, pady=(8, 4))
        for name, desc in _SF_MODELS_INFO:
            row = tk.Frame(model_f, bg=C["card"])
            row.pack(fill="x", padx=12, pady=1)
            # 说明在行内折行：与定宽的模型名同行，窄窗口下后半截会被卡片右缘裁掉
            model_lbl = tk.Label(row, text=name, font=F["mono_sm_b"], bg=C["card"], fg=C["text"], width=26, anchor="w")
            model_lbl.pack(side="left")
            desc_lbl = tk.Label(
                row, text=_(desc), font=F["small"], bg=C["card"], fg=C["sub"], anchor="w", justify="left"
            )
            desc_lbl.pack(side="left", padx=(4, 0))
            bind_follower_wrap(row, desc_lbl, [model_lbl], extra=8)
        tk.Label(model_f, text="", bg=model_f.cget("bg")).pack(pady=2)

        self.sf_var, self.sf_entry = key_field(inner, _("wz_sf_key_label"), self.cfg.get("sf_key", ""), padx=PX)
        sf_btns = tk.Frame(inner, bg=C["bg"])
        sf_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(sf_btns, _("wz_sf_register"), "https://cloud.siliconflow.cn/", self)
        link_button(sf_btns, _("wz_sf_get_key"), "https://cloud.siliconflow.cn/account/ak", self)
        hint(inner, _("wizard_llm_sf_steps"))
        divider(inner)

        # ════════════════════════════════════════════════════════
        #   2. DeepSeek 官方 API：Flash / Pro 预设专用
        # ════════════════════════════════════════════════════════
        section_header(inner, "2", _("wizard_llm_ds_section_title"), _("wizard_llm_ds_section_sub"), C["purple_soft"])
        info_card(inner, [_("wizard_llm_deepseek_hint")])
        self.deepseek_var, self.deepseek_entry = key_field(
            inner, _("wizard_llm_deepseek_key_label"), self.cfg.get("deepseek_key", ""), padx=PX
        )
        ds_btns = tk.Frame(inner, bg=C["bg"])
        ds_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(ds_btns, _("wizard_llm_deepseek_platform_btn"), "https://platform.deepseek.com", self)
        # 取 Key 页面的地址取自 DeepSeek 官方文档「apply for an API key」的链接
        link_button(ds_btns, _("wizard_llm_ds_get_key_btn"), "https://platform.deepseek.com/api_keys", self)

        # ════════════════════════════════════════════════════════
        #   底部说明：密钥的去向
        # ════════════════════════════════════════════════════════
        divider(inner)
        privacy_f = tk.Frame(inner, bg="#0d1f0d", highlightbackground="#1a4a1a", highlightthickness=1)
        privacy_f.pack(fill="x", padx=PX, pady=(0, 24))
        privacy_lines = []
        for line in (_("wizard_llm_privacy_1"), _("wizard_llm_privacy_2"), _("wizard_llm_privacy_3")):
            lbl = tk.Label(privacy_f, text=line, font=F["body"], bg="#0d1f0d", fg=C["ok"], anchor="w", justify="left")
            lbl.pack(fill="x", anchor="w", padx=14, pady=2)
            privacy_lines.append(lbl)
        bind_wraplength(privacy_f, privacy_lines)
        tk.Label(privacy_f, text="", bg=privacy_f.cget("bg")).pack(pady=2)

        # 预设与两把 Key 的任何改动都即时反映到预设卡片的选中态和顶部状态条
        self.preset_var.trace_add("write", lambda *_: self._on_choice_changed())
        for var in (self.sf_var, self.deepseek_var):
            var.trace("w", lambda *_: self._refresh_status_banner())
        self._on_choice_changed()

    # ──────────────────────────────────────────────────────────────
    #   状态与选中态
    # ──────────────────────────────────────────────────────────────
    def _live_cfg(self) -> dict:
        """Snapshot of what is typed right now: keys stripped, preset normalised."""
        return {
            "prompt_llm_preset": normalize_preset(self.preset_var.get()),
            "sf_key": self.sf_var.get().strip(),
            "deepseek_key": self.deepseek_var.get().strip(),
        }

    def _on_choice_changed(self):
        self._refresh_preset_cards()
        self._refresh_status_banner()

    def _refresh_status_banner(self):
        """Recompute the banner from the selected preset and the keys typed so far.

        It used to be computed once when the window opened, so it kept saying
        "not usable" after the missing key was typed in or another preset picked.
        """
        cfg = self._live_cfg()
        preset = cfg["prompt_llm_preset"]
        missing = missing_llm_key(cfg)
        if preset in _DEEPSEEK_PRESET_MODELS:
            label = _DEEPSEEK_PRESET_MODELS[preset][1]
            if missing:
                # 生成时按预设路由，只认 DeepSeek Key：存了硅基流动 Key 也用不了
                bg, fg = C["dis_bg"], C["chip_bad_fg"]
                msg = _("wizard_llm_status_deepseek_missing", label=label)
            else:
                bg, fg = C["chip_alt_bg"], C["purple_soft"]
                msg = _("wizard_llm_status_deepseek_ready", label=label)
        elif not missing:
            bg, fg = C["chip_ok_bg"], C["chip_ok_fg"]
            msg = _("wizard_llm_status_sf_ready")
        elif cfg["deepseek_key"]:
            bg, fg = C["chip_alt_bg"], C["purple_soft"]
            msg = _("wizard_llm_status_deepseek_select")
        else:
            bg, fg = C["dis_bg"], C["chip_bad_fg"]
            msg = _("wizard_llm_status_none")
        self._banner.config(bg=bg)
        self._banner_lbl.config(bg=bg, fg=fg, text=msg)

    def _refresh_preset_cards(self):
        """把当前 preset_var 的值投射为整行卡片的明确选中态。"""
        selected = self.preset_var.get()
        for key, (card, indicator, text_f, title_lbl, desc_lbl, badge, accent) in self._preset_cards.items():
            is_selected = key == selected
            bg = "#2e1f5c" if is_selected else C["card"]
            border = accent if is_selected else C["sep"]
            card.config(bg=bg, highlightbackground=border)
            indicator.config(text="●" if is_selected else "○", bg=bg, fg=accent if is_selected else C["text_muted"])
            text_f.config(bg=bg)
            title_lbl.config(bg=bg)
            desc_lbl.config(bg=bg, fg=C["purple_soft"] if is_selected else C["sub"])
            badge.config(
                text=_("wizard_llm_selected") if is_selected else _("wizard_llm_click_select"),
                bg=bg,
                fg=accent if is_selected else C["text_muted"],
            )

    # ──────────────────────────────────────────────────────────────
    #   保存
    # ──────────────────────────────────────────────────────────────
    def _save(self):
        sf = self.sf_var.get().strip()
        deepseek = self.deepseek_var.get().strip()
        preset = normalize_preset(self.preset_var.get())
        missing = missing_llm_key({"prompt_llm_preset": preset, "sf_key": sf, "deepseek_key": deepseek})
        if missing == "deepseek_key":
            self._status_lbl.config(text=_("wizard_llm_warn_deepseek_needed"), fg=C["warn"])
            return
        if missing == "sf_key":
            self._status_lbl.config(text=_("wizard_llm_warn_auto_need_key"), fg=C["warn"])
            return

        self.cfg["sf_key"] = sf
        self.cfg["deepseek_key"] = deepseek
        self.cfg["prompt_llm_preset"] = preset
        try:
            save_config(self.cfg)
        except OSError as exc:
            messagebox.showerror(_("dlg_tip"), _("wizard_save_failed", err=str(exc)), parent=self)
            return
        self._dirty = False
        self.on_save(self.cfg)
        self._on_close()
