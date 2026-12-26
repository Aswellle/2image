"""
ui/wizard_free.py — configuration wizard for the providers routed as free.

One numbered card per provider (API key, sign-up / key links, and a model
dropdown wherever the family has a catalog), followed by the variant-quality
switch and the "show on startup" option. Model dropdowns take their choices
from config/model_catalog.py through ui/model_choice.py.

"Free" is the routing tier, not a promise: several providers here bill per use
once a quota is gone (see OVERAGE_PROVIDERS in services/generation/budget.py).
"""

import tkinter as tk
from tkinter import messagebox
from typing import Callable

from config.fonts import F
from config.i18n import _
from config.model_catalog import (
    DASHSCOPE_DEFAULT,
    DASHSCOPE_MODELS,
    DASHSCOPE_NAMES,
    GEMINI_IMAGE_DEFAULT,
    GEMINI_IMAGE_MODELS,
    GEMINI_IMAGE_NAMES,
)
from config.theme import DARK_THEME as C
from config.ui_geometry import scaled
from services.providers.openrouter import DEFAULT_MODEL as OPENROUTER_DEFAULT_MODEL
from ui.components import bind_wraplength
from ui.components.choice_row import dropdown_row
from ui.components.key_field import inline_entry, key_field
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
from ui.model_choice import model_choices, model_id_from_display


class ConfigWizard(tk.Toplevel):
    """免费接口配置向导（v5）。"""

    def __init__(self, parent: tk.Tk, cfg: dict, on_save: Callable[[dict], None]):
        super().__init__(parent)
        self.transient(parent)  # 模态归属主窗：grab 期间点击外部不会推到主窗后面
        self.cfg = cfg.copy()
        self.on_save = on_save
        self._closing = False
        self._dirty = False
        self._saved = False

        self.title(_("wizard_free_title"))
        self.configure(bg=C["bg"])
        self.resizable(True, True)
        self.minsize(scaled(self, 680), scaled(self, 600))
        self.grab_set()
        self.focus_set()
        self.update_idletasks()
        # 窗口几何按缩放系数放大并钳制屏幕（高 DPI 下字体放大，
        # 固定逻辑窗宽会让内容溢出窗口右缘）
        w = scaled(self, 820)
        sh = self.winfo_screenheight()
        h = min(scaled(self, 960), sh - 80)
        x = parent.winfo_x() + (parent.winfo_width() - w) // 2
        y = parent.winfo_y() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")
        self.bind("<Escape>", lambda _e: self._on_close())
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()
        for _var in [
            self.sf_var,
            self.cf_id_var,
            self.cf_tok_var,
            self.ml_var,
            self.sg_var,
            self.hf_var,
            self.sh_var,
            self.ta_var,
            self.gm_var,
            self.gm_model_var,
            self.qual_var,
            self.pk_var,
            self.ds_var,
            self.ds_model_var,
            self.br_var,
            self.or_var,
            self.or_model_var,
            self.poll_enabled_var,
            self.show_wiz_var,
        ]:
            _var.trace("w", lambda *_: setattr(self, "_dirty", True))

    # ── 关闭 ──────────────────────────────────────────────────
    # 滚轮绑定挂在窗口自身（见 wizard_kit.scroll_area），随窗口销毁自动失效，无需解绑
    def _on_close(self):
        if self._closing:
            return
        if self._dirty:
            if not messagebox.askyesno(
                _("wz_close_title"), _("wz_close_msg"), parent=self, icon="warning", default=messagebox.NO
            ):
                return
        self._closing = True
        # 未保存就关闭（跳过/取消）→ 不再自动弹出；已保存则尊重复选框，
        # 否则「下次启动不再显示」的勾选状态会被关闭动作无条件覆盖。
        if not self._saved:
            self.cfg["show_wizard_on_start"] = False
            from config.settings import save_config

            try:
                save_config(self.cfg)
            except OSError as exc:
                messagebox.showerror(_("dlg_tip"), _("wizard_save_failed", err=str(exc)), parent=self)
        self.destroy()

    def _build(self):
        PX = PADX
        # 标题栏写窗口标题：此前是「配置接口密钥」，与窗口标题「免费接口配置」对不上
        header_bar(self, _("wizard_free_title"), _("wz_hdr_subtitle"), bg=C["acc"], subtitle_fg=C["sub"])
        action_bar(self, _("btn_save_and_start"), self._save, _("btn_skip"), self._on_close)
        _canvas, inner = scroll_area(self)

        # ════════════════════════════════════════════════════════
        #   1. 硅基流动（强烈推荐）
        # ══════════════════════════════════════════════════════
        section_header(inner, "1", _("wz_sf_title"), _("wz_sf_tag"), C["ok"], PX)
        info_card(
            inner,
            [
                _("wz_sf_info1"),
                _("wz_sf_info2"),
                _("wz_sf_info3"),
            ],
            PX,
        )
        self.sf_var, self.sf_entry = key_field(inner, _("wz_sf_key_label"), self.cfg.get("sf_key", ""), padx=PX)
        sf_btns = tk.Frame(inner, bg=C["bg"])
        sf_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(sf_btns, _("wz_sf_register"), "https://cloud.siliconflow.cn/", self)
        link_button(sf_btns, _("wz_sf_get_key"), "https://cloud.siliconflow.cn/account/ak", self)
        hint(inner, _("wz_sf_hint"), PX)

        # ══════════════════════════════════════════════════════
        #   2. Pollinations.AI（完全免费，无需 Key）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "2", _("wz_poll_title"), _("wz_poll_tag"), C["ok"], PX)
        info_card(
            inner,
            [
                _("wz_poll_info1"),
                _("wz_poll_info2"),
                _("wz_poll_info3"),
            ],
            PX,
        )
        poll_f = tk.Frame(inner, bg=C["card"], highlightbackground=C["ok"], highlightthickness=1)
        poll_f.pack(fill="x", padx=PX, pady=(8, 0))
        poll_inner = tk.Frame(poll_f, bg=C["card"])
        poll_inner.pack(fill="x", padx=12, pady=10)
        self.poll_enabled_var = tk.BooleanVar(value=self.cfg.get("pollinations_enabled", True))
        tk.Checkbutton(
            poll_inner,
            text=_("wz_poll_enable"),
            variable=self.poll_enabled_var,
            font=F["btn"],
            bg=C["card"],
            fg=C["ok"],
            activebackground=C["card"],
            activeforeground=C["text"],
            selectcolor=C["entry"],
        ).pack(anchor="w")
        tk.Label(poll_inner, text=_("wz_poll_enable_desc"), font=F["small_i"], bg=C["card"], fg=C["sub"]).pack(
            anchor="w", pady=(2, 0)
        )
        # 可选 Key：Pollinations 新平台可能要求鉴权，留一个输入位。
        # 与其他分区同一顺序——先输入行，后链接按钮
        self.pk_var, self.pk_entry = key_field(
            inner, _("wz_poll_key_label"), self.cfg.get("pollinations_key", ""), padx=PX
        )
        poll_btns = tk.Frame(inner, bg=C["bg"])
        poll_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(poll_btns, _("wz_poll_website"), "https://pollinations.ai", self)

        # ══════════════════════════════════════════════════════
        #   3. Cloudflare Workers AI
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "3", _("wz_cf_title"), _("wz_cf_tag"), "#60a5fa", PX)
        info_card(
            inner,
            [
                _("wz_cf_info1"),
                _("wz_cf_info2"),
                _("wz_cf_info3"),
                _("wz_cf_info4"),
            ],
            PX,
        )

        self.cf_id_var, self.cf_id_entry = key_field(
            inner, _("wz_cf_account_label"), self.cfg.get("cf_account_id", ""), padx=PX, secret=False
        )

        self.cf_tok_var, self.cf_tok_entry = key_field(
            inner, _("wz_cf_token_label"), self.cfg.get("cf_api_token", ""), padx=PX
        )

        cf_btns = tk.Frame(inner, bg=C["bg"])
        cf_btns.pack(fill="x", padx=PX, pady=(10, 0))
        link_button(cf_btns, _("wz_cf_register"), "https://dash.cloudflare.com", self)
        link_button(cf_btns, _("wz_cf_create_token"), "https://dash.cloudflare.com/profile/api-tokens", self)
        link_button(cf_btns, _("wz_cf_docs"), "https://developers.cloudflare.com/workers-ai/models/", self)
        hint(inner, _("wz_cf_hint"), PX)

        # ══════════════════════════════════════════════════════
        #   4. ModelsLab
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "4", _("wz_ml_title"), _("wz_ml_tag"), "#a78bfa", PX)
        info_card(
            inner,
            [
                _("wz_ml_info1"),
                _("wz_ml_info2"),
                _("wz_ml_info3"),
                _("wz_ml_info4"),
            ],
            PX,
        )
        self.ml_var, self.ml_entry = key_field(inner, _("wz_ml_key_label"), self.cfg.get("modelslab_key", ""), padx=PX)
        ml_btns = tk.Frame(inner, bg=C["bg"])
        ml_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(ml_btns, _("wz_ml_register"), "https://modelslab.com", self)
        link_button(ml_btns, _("wz_ml_get_key"), "https://modelslab.com/dashboard/api-keys", self)
        hint(inner, _("wz_ml_hint"), PX)

        # ══════════════════════════════════════════════════════
        #   5. Segmind（注册送 $5）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "5", _("wz_sg_title"), _("wz_sg_tag"), C["gold"], PX)
        info_card(
            inner,
            [
                _("wz_sg_info1"),
                _("wz_sg_info2"),
                _("wz_sg_info3"),
            ],
            PX,
        )
        self.sg_var, self.sg_entry = key_field(inner, _("wz_sg_key_label"), self.cfg.get("segmind_key", ""), padx=PX)
        sg_btns = tk.Frame(inner, bg=C["bg"])
        sg_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(sg_btns, _("wz_sg_register"), "https://www.segmind.com", self)
        link_button(sg_btns, _("wz_sg_get_key"), "https://platform.segmind.com/api-keys", self)

        # ══════════════════════════════════════════════════════
        #   6. HuggingFace
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "6", _("wz_hf_title"), _("wz_hf_tag"), C["warn"], PX)
        info_card(
            inner,
            [
                _("wz_hf_info1"),
                _("wz_hf_info2"),
            ],
            PX,
        )
        self.hf_var, self.hf_entry = key_field(inner, _("wz_hf_key_label"), self.cfg.get("hf_token", ""), padx=PX)
        hf_btns = tk.Frame(inner, bg=C["bg"])
        hf_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(hf_btns, _("wz_hf_register"), "https://huggingface.co/join", self)
        link_button(hf_btns, _("wz_hf_create_token"), "https://huggingface.co/settings/tokens/new?tokenType=read", self)

        # ══════════════════════════════════════════════════════
        #   7. StableHorde（兜底）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "7", _("wz_sh_title"), _("wz_sh_tag"), C["sub"], PX)
        info_card(
            inner,
            [
                _("wz_sh_info1"),
                _("wz_sh_info2"),
            ],
            PX,
        )
        self.sh_var, self.sh_entry = key_field(
            inner, _("wz_sh_key_label"), self.cfg.get("stablehorde_key", ""), padx=PX
        )
        sh_btns = tk.Frame(inner, bg=C["bg"])
        sh_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(sh_btns, _("wz_sh_register"), "https://stablehorde.net/register", self)

        # ══════════════════════════════════════════════════════
        #   8. Together AI（v5 新增）
        # ══════════════════════════════════════════════════════
        divider(inner)
        # 弃用提示用警示色：这一档的标签写的是官方弃用日期，不是卖点
        section_header(inner, "8", _("wz_ta_title"), _("wz_ta_tag"), C["warn"], PX)
        info_card(
            inner,
            [
                _("wz_ta_info1"),
                _("wz_ta_info2"),
                _("wz_ta_info3"),
            ],
            PX,
        )
        self.ta_var, self.ta_entry = key_field(inner, _("wz_ta_key_label"), self.cfg.get("together_key", ""), padx=PX)
        ta_btns = tk.Frame(inner, bg=C["bg"])
        ta_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(ta_btns, _("wz_ta_register"), "https://api.together.ai/", self)
        link_button(ta_btns, _("wz_ta_get_key"), "https://api.together.ai/settings/api-keys", self)
        hint(inner, _("wz_ta_hint"), PX)

        # ══════════════════════════════════════════════════════
        #   9. Google Gemini Nano Banana（v5 新增，v7 更新）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "9", _("wz_gm_title"), _("wz_gm_tag"), C["ok"], PX)
        info_card(
            inner,
            [
                _("wz_gm_info1"),
                _("wz_gm_info2"),
                _("wz_gm_info3"),
                _("wz_gm_info4"),
            ],
            PX,
        )
        self.gm_var, self.gm_entry = key_field(inner, _("wz_gm_key_label"), self.cfg.get("gemini_key", ""), padx=PX)
        gm_btns = tk.Frame(inner, bg=C["bg"])
        gm_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(gm_btns, _("wz_gm_register"), "https://aistudio.google.com/", self)
        link_button(gm_btns, _("wz_gm_get_key"), "https://aistudio.google.com/app/apikey", self)
        hint(inner, _("wz_gm_hint"), PX)
        self._gemini_name_to_id = {v: k for k, v in GEMINI_IMAGE_NAMES.items()}
        gm_values, gm_current = model_choices(
            GEMINI_IMAGE_MODELS, GEMINI_IMAGE_NAMES, self.cfg.get("gemini_model", GEMINI_IMAGE_DEFAULT)
        )
        self.gm_model_var, _box = dropdown_row(inner, _("wz_gm_model_label"), gm_values, gm_current)

        # ══════════════════════════════════════════════════════
        #   10. 阿里云 DashScope 通义万相（v7 新增）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "10", _("wz_ds_title"), _("wz_ds_tag"), "#ff6a00", PX)
        info_card(
            inner,
            [
                # 默认模型取自目录：目录换代时介绍跟着变，不再写死旧模型名
                _("wz_ds_info1", model=DASHSCOPE_DEFAULT),
                _("wz_ds_info2"),
                _("wz_ds_info3"),
                _("wz_ds_info4"),
            ],
            PX,
        )
        self.ds_var, self.ds_entry = key_field(inner, _("wz_ds_key_label"), self.cfg.get("dashscope_key", ""), padx=PX)
        ds_btns = tk.Frame(inner, bg=C["bg"])
        ds_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(ds_btns, _("wz_ds_register"), "https://dashscope.console.aliyun.com/", self)
        link_button(ds_btns, _("wz_ds_get_key"), "https://dashscope.console.aliyun.com/apiKey", self)
        # 模型下拉：此前本族只能手改 config.json 才能换模型
        self._ds_name_to_id = {v: k for k, v in DASHSCOPE_NAMES.items()}
        ds_values, ds_current = model_choices(
            DASHSCOPE_MODELS, DASHSCOPE_NAMES, self.cfg.get("dashscope_model", DASHSCOPE_DEFAULT)
        )
        self.ds_model_var, _box = dropdown_row(inner, _("wz_ds_model_label"), ds_values, ds_current)

        # ══════════════════════════════════════════════════════
        #   11. Bria AI（v7 新增）
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "11", _("wz_br_title"), _("wz_br_tag"), C["purple_soft"], PX)
        info_card(
            inner,
            [
                _("wz_br_info1"),
                _("wz_br_info2"),
                _("wz_br_info3"),
            ],
            PX,
        )
        self.br_var, self.br_entry = key_field(inner, _("wz_br_key_label"), self.cfg.get("bria_key", ""), padx=PX)
        br_btns = tk.Frame(inner, bg=C["bg"])
        br_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(br_btns, _("wz_br_register"), "https://platform.bria.ai/", self)

        # ══════════════════════════════════════════════════════
        #   12. OpenRouter 统一 Image API
        # ══════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, "12", _("wz_or_title"), _("wz_or_tag"), C["ok"], PX)
        info_card(
            inner,
            [
                _("wz_or_info1"),
                _("wz_or_info2"),
                _("wz_or_info3"),
            ],
            PX,
        )
        self.or_var, self.or_entry = key_field(inner, _("wz_or_key_label"), self.cfg.get("openrouter_key", ""), padx=PX)
        or_btns = tk.Frame(inner, bg=C["bg"])
        or_btns.pack(fill="x", padx=PX, pady=(8, 0))
        link_button(or_btns, _("wz_or_register"), "https://openrouter.ai/keys", self)
        # 模型是手填的 ID：OpenRouter 在册清单随时变，收不进固定目录。位置与
        # Gemini / 通义万相一致（密钥 → 链接按钮 → 模型），外观与密钥行同一套
        or_model_row = tk.Frame(inner, bg=C["bg"])
        or_model_row.pack(fill="x", padx=PX, pady=(8, 0))
        tk.Label(or_model_row, text=_("wz_or_model_label"), font=F["body"], bg=C["bg"], fg=C["sub"]).pack(side="left")
        self.or_model_var = tk.StringVar(value=self.cfg.get("openrouter_model", OPENROUTER_DEFAULT_MODEL))
        self.or_model_entry = inline_entry(or_model_row, self.or_model_var)

        # ════════════════════════════════════════════════════════
        #   变体质量模式（设置项，不占接口编号）
        # ════════════════════════════════════════════════════════
        divider(inner)
        section_header(inner, None, _("wz_qual_title"), _("wz_qual_subtitle"), C["sub"], PX)

        qual_card = tk.Frame(inner, bg=C["card"], highlightbackground=C["sep"], highlightthickness=1)
        qual_card.pack(fill="x", padx=PX, pady=(4, 0))
        qual_inner = tk.Frame(qual_card, bg=C["card"])
        qual_inner.pack(fill="x", padx=16, pady=12)

        self.qual_var = tk.StringVar(value=self.cfg.get("variant_quality", "high"))

        for val, label, desc, tag_col in [
            ("high", _("wz_qual_high"), _("wz_qual_high_desc"), C["ok"]),
            ("standard", _("wz_qual_std"), _("wz_qual_std_desc"), C["warn"]),
        ]:
            row = tk.Frame(qual_inner, bg=C["card"])
            row.pack(fill="x", pady=3)
            tk.Radiobutton(
                row,
                text=label,
                variable=self.qual_var,
                value=val,
                font=F["btn"],
                bg=C["card"],
                fg=tag_col,
                activebackground=C["card"],
                activeforeground=C["text"],
                selectcolor=C["entry"],
            ).pack(anchor="w")
            # 说明另起一行并随卡片宽度折行：与单选按钮同行时分不到足够宽度，
            # 英文说明的后半截会被右侧裁掉
            note = tk.Label(row, text=desc, font=F["small_i"], bg=C["card"], fg=C["sub"], justify="left", anchor="w")
            note.pack(fill="x", padx=(28, 0))
            bind_wraplength(row, [note], padx_total=36)

        # ── 启动选项 ────────────────────────────────────────────
        divider(inner)
        opts_f = tk.Frame(inner, bg=C["bg"])
        opts_f.pack(fill="x", padx=PX, pady=(0, 24))
        # 勾选项语义是「下次启动不再显示」，必须与 show_wizard_on_start
        # 相反；旧实现直接取正向值，导致默认勾选且保存后反而关闭向导。
        self.show_wiz_var = tk.BooleanVar(value=not self.cfg.get("show_wizard_on_start", True))
        tk.Checkbutton(
            opts_f,
            text=_("wz_hide_on_startup"),
            variable=self.show_wiz_var,
            font=F["body"],
            bg=C["bg"],
            fg=C["sub"],
            activebackground=C["bg"],
            activeforeground=C["text"],
            selectcolor=C["entry"],
        ).pack(anchor="w")

    def _save(self):
        self.cfg["sf_key"] = self.sf_var.get().strip()
        self.cfg["hf_token"] = self.hf_var.get().strip()
        self.cfg["stablehorde_key"] = self.sh_var.get().strip()
        self.cfg["segmind_key"] = self.sg_var.get().strip()
        self.cfg["pollinations_enabled"] = self.poll_enabled_var.get()
        self.cfg["cf_account_id"] = self.cf_id_var.get().strip()
        self.cfg["cf_api_token"] = self.cf_tok_var.get().strip()
        self.cfg["modelslab_key"] = self.ml_var.get().strip()
        self.cfg["together_key"] = self.ta_var.get().strip()  # v5 新增
        self.cfg["gemini_key"] = self.gm_var.get().strip()  # v5 新增
        # Gemini 图像模型（显示名映射回 ID；目录外的手填 ID 原样保留）
        self.cfg["gemini_model"] = model_id_from_display(
            self.gm_model_var.get(), self._gemini_name_to_id, GEMINI_IMAGE_DEFAULT
        )
        self.cfg["pollinations_key"] = self.pk_var.get().strip()  # v7 新增
        self.cfg["dashscope_key"] = self.ds_var.get().strip()  # v7 新增
        self.cfg["dashscope_model"] = model_id_from_display(
            self.ds_model_var.get(), self._ds_name_to_id, DASHSCOPE_DEFAULT
        )
        self.cfg["bria_key"] = self.br_var.get().strip()  # v7 新增
        self.cfg["openrouter_key"] = self.or_var.get().strip()
        self.cfg["openrouter_model"] = self.or_model_var.get().strip() or OPENROUTER_DEFAULT_MODEL
        self.cfg["variant_quality"] = self.qual_var.get()
        self.cfg["show_wizard_on_start"] = not self.show_wiz_var.get()
        from config.settings import save_config

        try:
            save_config(self.cfg)
        except OSError as exc:
            messagebox.showerror(_("dlg_tip"), _("wizard_save_failed", err=str(exc)), parent=self)
            return
        self._dirty = False
        self.on_save(self.cfg)
        # 走统一关闭路径：解绑全局滚轮回调，并保留本次保存的启动选项
        self._saved = True
        self._on_close()
