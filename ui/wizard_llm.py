"""
ui/wizard_llm.py
AI 提示词助手 · 推理模型密钥配置向导

独立于生图密钥向导（wizard_free/paid），专门引导用户配置
用于生成生图提示词的 LLM 推理模型 API Key。

支持的通道（按推荐顺序，共 3 个预设）：
  1. 硅基流动 SiliconFlow  →  sf_key（自动候选：DeepSeek-V3.2 / V3.1-Terminus / Qwen3-8B）
  2. DeepSeek 官方 API      →  deepseek_key（显式 Flash / Pro 预设）

硅基流动的 Key 与生图配置共用；DeepSeek 官方 Key 专供 AI 提示词
助手的 Flash / Pro 预设。（原 HuggingFace 兜底通道走已废弃的
api-inference 端点，已随本向导移除。）
"""

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from config.fonts import F
from config.i18n import _
from config.settings import save_config
from config.theme import DARK_THEME as C
from config.ui_geometry import fit_to_workarea, scaled
from services.prompt_assistant import normalize_preset
from ui.components import bind_follower_wrap, bind_wraplength, wheel_steps
from ui.external_link import open_url
from ui.tooltip import attach_tooltip
from ui.icons import glyph, icon_font

# ── 每个模型通道的展示信息 ────────────────────────────────────────
# 说明文案存键名，渲染时经 _() 按当前语言解析（勿在模块级求值）
_SF_MODELS_INFO = [
    ("🥇 DeepSeek-V3.2", "llm_info_sf_1"),
    ("   DeepSeek-V3.1-Terminus", "llm_info_sf_2"),
    ("   Qwen3-8B", "llm_info_sf_3"),
]

_DEEPSEEK_PRESETS_INFO = [
    ("deepseek_flash", "wizard_llm_preset_flash_title", "llm_info_ds_flash"),
    ("deepseek_pro", "wizard_llm_preset_pro_title", "llm_info_ds_pro"),
]


class LLMWizard(tk.Toplevel):
    """AI 提示词助手模型密钥配置向导（模态对话框）。"""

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
        # 滚轮绑定挂在窗口自身（见 _build），随窗口销毁自动失效，无需解绑
        self.destroy()

    # ──────────────────────────────────────────────────────────────
    #   构建界面
    # ──────────────────────────────────────────────────────────────
    def _build(self):
        PX = 24

        # ── 底部按钮（先 pack，确保不被内容挤掉）────────────────────
        bot = tk.Frame(self, bg=C["panel"])
        bot.pack(fill="x", side="bottom")
        tk.Button(
            bot,
            text=_("wizard_llm_btn_save_close"),
            font=F["h2"],
            bg=C["ok"],
            fg=C["ok_fg"],
            bd=0,
            padx=24,
            pady=10,
            cursor="hand2",
            command=self._save,
        ).pack(side="right", padx=20, pady=12)
        tk.Button(
            bot,
            text=_("wizard_llm_btn_later"),
            font=F["body"],
            bg=C["panel"],
            fg=C["sub"],
            bd=0,
            padx=16,
            pady=10,
            cursor="hand2",
            command=self._on_close,
        ).pack(side="right", pady=12)
        self._status_lbl = tk.Label(bot, text="", font=F["body"], bg=C["panel"], fg=C["ok"])
        self._status_lbl.pack(side="left", padx=16, pady=12)

        # ── 标题栏 ──────────────────────────────────────────────────
        # 紫色，区别于生图向导的蓝色；副标题独占标题下方整行并按
        # 行宽折行（高 DPI 缩放下同行布局会超出固定窗宽被裁）
        hdr = tk.Frame(self, bg=C["purple_deep"])
        hdr.pack(fill="x")
        tk.Label(
            hdr,
            text=_("wizard_llm_header_title"),
            font=(F["_sans"], 15, "bold"),
            bg=C["purple_deep"],
            fg="white",
        ).pack(anchor="w", padx=20, pady=(14, 2))
        hdr_sub = tk.Label(
            hdr,
            text=_("wizard_llm_header_subtitle"),
            font=F["body"],
            bg=C["purple_deep"],
            fg=C["purple_soft"],
            anchor="w",
            justify="left",
        )
        hdr_sub.pack(fill="x", padx=20, pady=(0, 10))
        bind_wraplength(hdr, [hdr_sub], padx_total=40, floor=200)

        # ── 可滚动内容区 ────────────────────────────────────────────
        fo = tk.Frame(self, bg=C["bg"])
        fo.pack(fill="both", expand=True)
        cv = tk.Canvas(fo, bg=C["bg"], bd=0, highlightthickness=0)
        vsb = ttk.Scrollbar(fo, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)

        inner = tk.Frame(cv, bg=C["bg"])
        cwin = cv.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        cv.bind("<Configure>", lambda e: cv.itemconfig(cwin, width=e.width))

        _wheel_acc = [0.0]  # 滚轮不足一格的增量累计器

        def _scroll(e):
            if self._closing:
                return
            try:
                steps = wheel_steps(_wheel_acc, e.delta)
                if steps:
                    cv.yview_scroll(steps, "units")
            except tk.TclError:
                pass

        def _scroll_up(e):
            if self._closing:
                return
            try:
                cv.yview_scroll(-1, "units")
            except tk.TclError:
                pass

        def _scroll_dn(e):
            if self._closing:
                return
            try:
                cv.yview_scroll(1, "units")
            except tk.TclError:
                pass

        # 滚轮绑在窗口自身：bind_all 是进程级的唯一槽位，会冲掉/被冲掉
        # 其他窗口（统计看板、对比窗）的滚轮绑定
        self.bind("<MouseWheel>", _scroll)
        self.bind("<Button-4>", _scroll_up)
        self.bind("<Button-5>", _scroll_dn)

        # ══════════════════════════════════════════════════════════
        #   顶部：已配置状态提示
        # ══════════════════════════════════════════════════════════
        self._build_status_banner(inner, PX)

        # ══════════════════════════════════════════════════════════
        #   模型预设：自动 / DeepSeek Pro / DeepSeek Flash
        # ══════════════════════════════════════════════════════════
        self._section(
            inner, "0", _("wizard_llm_preset_section_title"), _("wizard_llm_preset_section_sub"), C["purple_soft"], PX
        )
        preset_card = tk.Frame(inner, bg=C["panel"], highlightbackground=C["purple"], highlightthickness=1)
        preset_card.pack(fill="x", padx=PX, pady=(4, 0))
        self.preset_var = tk.StringVar(value=normalize_preset(self.cfg.get("prompt_llm_preset")))
        self._preset_cards = {}

        preset_header = tk.Frame(preset_card, bg=C["panel"])
        preset_header.pack(fill="x", padx=14, pady=(10, 5))
        # 徽标是固定宽度，先 pack 占位；提示文字在行内折行——窄窗口下排在最后的
        # 徽标会被压窄
        badge_lbl = tk.Label(
            preset_header, text=_("wizard_llm_current_badge"), font=F["small_b"], bg=C["panel"], fg=C["purple_soft"]
        )
        badge_lbl.pack(side="right")
        header_title = tk.Label(
            preset_header, text=_("wizard_llm_preset_header"), font=F["body_b"], bg=C["panel"], fg=C["purple_soft"]
        )
        header_title.pack(side="left")
        header_hint = tk.Label(
            preset_header,
            text=_("wizard_llm_preset_hint"),
            font=F["small"],
            bg=C["panel"],
            fg=C["text_muted"],
            justify="left",
        )
        header_hint.pack(side="left", padx=(10, 0))
        bind_follower_wrap(preset_header, header_hint, [header_title, badge_lbl], extra=24)

        presets = [
            ("siliconflow_auto", _("wizard_llm_preset_auto_title"), _("wizard_llm_preset_auto_desc"), C["ok"]),
            *[(key, _(name), _(desc), C["purple_soft"]) for key, name, desc in _DEEPSEEK_PRESETS_INFO],
        ]

        def _select_preset(key):
            self.preset_var.set(key)

        for key, title, desc, accent in presets:
            card = tk.Frame(
                preset_card, bg=C["panel"], highlightbackground=C["sep"], highlightthickness=1, cursor="hand2"
            )
            card.pack(fill="x", padx=12, pady=4)
            indicator = tk.Label(card, text="○", font=F["h2"], bg=C["panel"], fg=C["text_muted"], cursor="hand2")
            indicator.pack(side="left", padx=(12, 8), pady=9)
            text_f = tk.Frame(card, bg=C["panel"], cursor="hand2")
            # badge 先于文本区 pack：空间不足时最后 pack 的子项被裁，
            # 徽标是固定宽度必须先占位，文本区吃剩余宽度自行折行
            badge = tk.Label(
                card,
                text=_("wizard_llm_click_select"),
                font=F["small_b"],
                bg=C["panel"],
                fg=C["text_muted"],
                cursor="hand2",
            )
            badge.pack(side="right", padx=12)
            text_f.pack(side="left", fill="x", expand=True, pady=7)
            title_lbl = tk.Label(
                text_f, text=title, font=F["body_b"], bg=C["panel"], fg=accent, anchor="w", cursor="hand2"
            )
            title_lbl.pack(fill="x")
            desc_lbl = tk.Label(
                text_f,
                text=desc,
                font=F["small"],
                bg=C["panel"],
                fg=C["sub"],
                anchor="w",
                justify="left",
                cursor="hand2",
            )
            desc_lbl.pack(fill="x", pady=(2, 0))
            # 描述换行绑定到文本区实际宽度：英文预设说明更长，不绑定
            # 会把右侧「Click to Select」徽标顶出卡片边缘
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

        self.preset_var.trace_add("write", lambda *_: self._refresh_preset_cards())
        self._refresh_preset_cards()
        tk.Label(preset_card, text="", bg=C["panel"]).pack(pady=4)

        deepseek_row = tk.Frame(inner, bg=C["bg"])
        deepseek_row.pack(fill="x", padx=PX, pady=(10, 0))
        tk.Label(deepseek_row, text=_("wizard_llm_deepseek_key_label"), font=F["btn"], bg=C["bg"], fg=C["text"]).pack(
            anchor="w"
        )
        ef_ds = tk.Frame(deepseek_row, bg=C["entry"])
        ef_ds.pack(fill="x", pady=(4, 0))
        self.deepseek_var = tk.StringVar(value=self.cfg.get("deepseek_key", ""))
        self.deepseek_entry = tk.Entry(
            ef_ds,
            textvariable=self.deepseek_var,
            show="*",
            bg=C["entry"],
            fg=C["text"],
            insertbackground="white",
            font=F["input"],
            bd=0,
            relief="flat",
        )
        self.deepseek_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=10)
        self._eye_btn(ef_ds, self.deepseek_entry)

        ds_btns = tk.Frame(inner, bg=C["bg"])
        ds_btns.pack(fill="x", padx=PX, pady=(8, 0))
        tk.Button(
            ds_btns,
            text=_("wizard_llm_deepseek_platform_btn"),
            font=F["body"],
            bg=C["cmp_a"],
            fg="white",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=lambda: open_url("https://platform.deepseek.com", self),
        ).pack(side="left")
        self._hint(inner, _("wizard_llm_deepseek_hint"), PX)

        # ══════════════════════════════════════════════════════════
        #   Section 1：硅基流动（强烈推荐）
        # ══════════════════════════════════════════════════════════
        self._section(inner, "1", _("wizard_llm_sf_section_title"), _("wizard_llm_sf_section_sub"), C["ok"], PX)

        self._info_card(
            inner,
            [
                _("wizard_llm_sf_info_1"),
                _("wizard_llm_sf_info_2"),
                _("wizard_llm_sf_info_3"),
            ],
            PX,
        )

        # 模型优先级展示
        model_f = tk.Frame(inner, bg=C["card"], highlightbackground=C["purple"], highlightthickness=1)
        model_f.pack(fill="x", padx=PX, pady=(6, 0))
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
        # 底部留白占位：背景与卡片同色，避免默认色渲染成白色竖条
        tk.Label(model_f, text="", bg=model_f.cget("bg")).pack(pady=2)

        # Key 输入
        key_row = tk.Frame(inner, bg=C["bg"])
        key_row.pack(fill="x", padx=PX, pady=(10, 0))
        tk.Label(key_row, text=_("wizard_llm_sf_key_label"), font=F["btn"], bg=C["bg"], fg=C["text"]).pack(anchor="w")
        ef0 = tk.Frame(key_row, bg=C["entry"])
        ef0.pack(fill="x", pady=(4, 0))
        self.sf_var = tk.StringVar(value=self.cfg.get("sf_key", ""))
        self.sf_entry = tk.Entry(
            ef0,
            textvariable=self.sf_var,
            show="*",
            bg=C["entry"],
            fg=C["text"],
            insertbackground="white",
            font=F["input"],
            bd=0,
            relief="flat",
        )
        self.sf_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=10)
        self._eye_btn(ef0, self.sf_entry)

        # 按钮
        sf_btns = tk.Frame(inner, bg=C["bg"])
        sf_btns.pack(fill="x", padx=PX, pady=(8, 0))
        tk.Button(
            sf_btns,
            text=_("wizard_llm_sf_register_btn"),
            font=F["body"],
            bg=C["ok"],
            fg=C["ok_fg"],
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=lambda: open_url("https://cloud.siliconflow.cn/i/free", self),
        ).pack(side="left")
        tk.Button(
            sf_btns,
            text=_("wizard_llm_sf_get_key_btn"),
            font=F["body"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=lambda: open_url("https://cloud.siliconflow.cn/account/ak", self),
        ).pack(side="left", padx=(8, 0))

        self._hint(inner, _("wizard_llm_sf_steps"), PX)

        # ══════════════════════════════════════════════════════════
        #   底部说明：数据安全
        # ══════════════════════════════════════════════════════════
        self._divider(inner)
        privacy_f = tk.Frame(inner, bg="#0d1f0d", highlightbackground="#1a4a1a", highlightthickness=1)
        privacy_f.pack(fill="x", padx=PX, pady=(0, 16))
        for line in [
            _("wizard_llm_privacy_1"),
            _("wizard_llm_privacy_2"),
            _("wizard_llm_privacy_3"),
        ]:
            tk.Label(
                privacy_f,
                text=line,
                font=F["body_b"] if line.startswith("🔒") else F["body"],
                bg="#0d1f0d",
                fg=C["ok"] if line.startswith("🔒") else C["ok"],
                anchor="w",
                justify="left",
            ).pack(anchor="w", padx=14, pady=(8 if line.startswith("🔒") else 2, 2))
        tk.Label(privacy_f, text="", bg=privacy_f.cget("bg")).pack(pady=2)

    # ──────────────────────────────────────────────────────────────
    #   顶部状态横幅
    # ──────────────────────────────────────────────────────────────
    def _build_status_banner(self, parent, px):
        sf_ok = bool(self.cfg.get("sf_key", "").strip())
        deepseek_ok = bool(self.cfg.get("deepseek_key", "").strip())
        preset = normalize_preset(self.cfg.get("prompt_llm_preset"))
        is_deepseek = preset in {"deepseek_pro", "deepseek_flash"}
        label = "DeepSeek Pro" if preset == "deepseek_pro" else "DeepSeek Flash"

        if is_deepseek and not deepseek_ok:
            # 生成时按预设路由，只认 DeepSeek Key：存了硅基流动 Key 也用不了
            bg, fg = C["dis_bg"], C["chip_bad_fg"]
            msg = _("wizard_llm_status_deepseek_missing", label=label)
        elif is_deepseek:
            bg, fg = C["chip_alt_bg"], C["purple_soft"]
            msg = _("wizard_llm_status_deepseek_ready", label=label)
        elif sf_ok:
            bg, fg = C["chip_ok_bg"], C["chip_ok_fg"]
            msg = _("wizard_llm_status_sf_ready")
        elif deepseek_ok:
            bg, fg = C["chip_alt_bg"], C["purple_soft"]
            msg = _("wizard_llm_status_deepseek_select")
        else:
            bg, fg = C["dis_bg"], C["chip_bad_fg"]
            msg = _("wizard_llm_status_none")

        banner = tk.Frame(parent, bg=bg)
        banner.pack(fill="x", padx=px, pady=(14, 4))
        banner_lbl = tk.Label(banner, text=msg, font=F["body_b"], bg=bg, fg=fg, anchor="w", padx=12, pady=8)
        banner_lbl.pack(fill="x")
        # 英文状态文案更长，绑定换行宽度防止右缘裁切
        bind_wraplength(banner, [banner_lbl], padx_total=24, floor=280)

    # ──────────────────────────────────────────────────────────────
    #   辅助组件（与 wizard_free 同款样式）
    # ──────────────────────────────────────────────────────────────
    def _section(self, parent, num, title, tag, tag_color, px=24):
        f = tk.Frame(parent, bg=C["bg"])
        f.pack(fill="x", padx=px, pady=(16, 4))
        badge = tk.Label(f, text=f" {num} ", font=F["btn"], bg=C["hl_deep"], fg="white")
        badge.pack(side="left")
        title_lbl = tk.Label(f, text=f"  {title}", font=F["h1"], bg=C["bg"], fg=C["text"])
        title_lbl.pack(side="left")
        tag_lbl = tk.Label(f, text=f"  {tag}", font=F["body"], bg=C["bg"], fg=tag_color, anchor="w", justify="left")
        tag_lbl.pack(side="left")
        # 分区标签换行绑定：英文标签更长，不绑定会溢出窗口右缘被裁
        bind_follower_wrap(f, tag_lbl, [badge, title_lbl], extra=28)

    def _refresh_preset_cards(self):
        """把当前 preset_var 的值投射为整行卡片的明确选中态。"""
        selected = self.preset_var.get()
        for key, (card, indicator, text_f, title_lbl, desc_lbl, badge, accent) in self._preset_cards.items():
            is_selected = key == selected
            bg = "#2e1f5c" if is_selected else C["panel"]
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

    def _info_card(self, parent, lines, px=24):
        card = tk.Frame(parent, bg=C["card"], highlightbackground=C["sep"], highlightthickness=1)
        card.pack(fill="x", padx=px, pady=(4, 0))
        labels = []
        for line in lines:
            lbl = tk.Label(card, text=line, font=F["body"], bg=C["card"], fg=C["sub"], anchor="w", justify="left")
            lbl.pack(fill="x", anchor="w", padx=16, pady=2)
            labels.append(lbl)
        bind_wraplength(card, labels)
        tk.Label(card, text="", bg=card.cget("bg")).pack(pady=2)

    def _hint(self, parent, text, px=24):
        # 换行宽度跟随内容区宽度（写死的 700 在窄窗口下行尾被裁）；各提示各用
        # 自己的容器做绑定，避免与内容区的 <Configure> 绑定互相覆盖
        box = tk.Frame(parent, bg=C["bg"])
        box.pack(fill="x", padx=px, pady=(6, 0))
        lbl = tk.Label(box, text=text, font=F["body_i"], bg=C["bg"], fg=C["warn"], justify="left", anchor="w")
        lbl.pack(fill="x")
        bind_wraplength(box, [lbl], padx_total=0)

    def _divider(self, parent):
        tk.Frame(parent, bg=C["sep"], height=1).pack(fill="x", padx=24, pady=12)

    def _eye_btn(self, parent, entry):
        showing = [False]

        def toggle():
            showing[0] = not showing[0]
            entry.config(show="" if showing[0] else "*")
            btn.config(text=glyph("eye_off") if showing[0] else glyph("eye"))

        btn = tk.Button(
            parent,
            text=glyph("eye"),
            font=icon_font(11),
            bg=C["entry"],
            fg=C["sub"],
            bd=0,
            padx=8,
            cursor="hand2",
            command=toggle,
        )
        btn.pack(side="right", padx=4)
        attach_tooltip(btn, "tip_toggle_key")
        # 绿边：idle 显示，获焦后隐藏
        parent.config(highlightbackground=C["ok"], highlightthickness=1)
        entry.bind("<FocusIn>", lambda _: parent.config(highlightbackground=C["entry"]), add="+")
        entry.bind("<FocusOut>", lambda _: parent.config(highlightbackground=C["ok"]), add="+")

    # ──────────────────────────────────────────────────────────────
    #   保存
    # ──────────────────────────────────────────────────────────────
    def _save(self):
        sf = self.sf_var.get().strip()
        deepseek = self.deepseek_var.get().strip()
        preset = normalize_preset(self.preset_var.get())

        if preset in {"deepseek_pro", "deepseek_flash"} and not deepseek:
            self._status_lbl.config(text=_("wizard_llm_warn_deepseek_needed"), fg=C["warn"])
            return
        if preset == "siliconflow_auto" and not sf:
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
