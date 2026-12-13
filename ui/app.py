"""
ui/app.py — 主应用窗口  v5.2
──────────────────────────────
在 v5 基础上重构：
  · 侧栏控件提取至 HistorySidebar (ui/sidebar.py)
  · 右侧主区控件提取至 MainContent (ui/main_content.py)
  · App 保留协调/编排逻辑
"""

import html
import os
import shutil
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

import requests
from PIL import Image

from config.fonts import F
from config.settings import load_config, save_config
from config.ui_geometry import fit_to_workarea, scaled, ui_scale
from data.repository import (
    get_all_entries,
    get_entry,
)
from services.application import GenerationController, MenuController, SettingsController
from services.generation.errors import ProviderError
from services.logger import log_to_file, redact_url_secrets
from services.providers import (
    COMMERCIAL_PROVIDERS,
    FREE_PROVIDERS,
    MULTI_KEY_PROVIDERS,
    OPTIONAL_KEY_PROVIDERS,
    PAID_PROVIDERS,
    PROVIDER_KEYS,
)

from config.i18n import STRINGS, _, get_language, init_language
from config.theme import DARK_THEME as C
from config.theme import init_theme, tag_color
from ui.button_states import install_button_state_defaults
from ui.components.toast import ToastManager
from ui.error_text import CODE_MSG_KEYS as _CODE_MSG_KEYS
from ui.main_content import MainContent
from ui.phrase_panel import PhrasePanel
from ui.prompt_wizard import PromptWizard
from ui.sidebar import HistorySidebar
from ui.viewer import ImageViewerWindow
from ui.wizard_free import ConfigWizard
from ui.wizard_paid import PaidWizard

SIDEBAR_DEF = 360
SIDEBAR_MIN = 240
SIDEBAR_MAX = 600
# 右侧工作区的最小可用宽度。生成行、工具行、预览工具栏都是单行不换行的
# 横向排列，低于各自需求宽度时末尾控件会被裁出可视区——最严重时
# 「🎨 生成」按钮完全消失、「✕ 清空对比」被压成 1px。
# 取值依据实测的按钮组需求宽度（英文界面最宽，已扣掉两条会自适应隐藏的
# 提示文字）：生成行 591 / 工具行 663 / 预览工具栏按钮 734。
# 取 760 覆盖最宽一组，并留出内边距余量。
# 侧栏上限因此必须随窗口收缩，而不是固定 600px。
CONTENT_MIN = 760
SASH_W = 6
MAX_NICK_LEN = 20  # 昵称/提示符显示截断长度


# 需要用户离开应用去处理（向导 / 接口控制台）才弹窗打断的错误码；
# 其余类型由状态栏概述 + 自动重试/换源兜住，不打断。
_DIALOG_CODES = frozenset({"not_configured", "auth_failed", "quota_exhausted"})


class App:
    """主窗口控制器 v5.2。侧栏/主区控件已提取至独立模块。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self._SASH_W = scaled(root, SASH_W)
        self._SIDEBAR_DEF = scaled(root, SIDEBAR_DEF)
        self._SIDEBAR_MIN = scaled(root, SIDEBAR_MIN)
        self._SIDEBAR_MAX = scaled(root, SIDEBAR_MAX)
        self._CONTENT_MIN = scaled(root, CONTENT_MIN)
        root.title(_("app_title"))
        # 窗口几何按系统缩放系数放大（DPI 感知进程下字体随缩放放大，
        # 固定逻辑窗宽会让内容按物理像素溢出），并钳制到屏幕工作区
        self._ui_scale = ui_scale(root)
        window_w, window_h = fit_to_workarea(root, scaled(root, 1380), scaled(root, 920))
        root.geometry(f"{window_w}x{window_h}")
        root.configure(bg=C["bg"])
        root.minsize(min(scaled(root, 1000), window_w), min(scaled(root, 720), window_h))
        # 所有按钮的按压/禁用态兜底（详见 ui/button_states.py）。
        # 必须在建任何控件之前装好，才能覆盖启动即上屏的按钮。
        install_button_state_defaults(root)
        if window_w < scaled(root, 1380) or window_h < scaled(root, 920):
            # 屏幕放不下缩放后的默认窗口 → 直接最大化
            root.state("zoomed")

        self.cfg = load_config()
        init_theme(self.cfg)
        init_language(self.cfg)

        # Initialize controllers
        self.menu_controller = MenuController(self)
        self.settings_controller = SettingsController(self)
        self.gen_controller = GenerationController(self)

        # 界面语言（zh-CN / en）——切换后重启生效
        self.SUPPORTED_LANGUAGES = {
            "zh-CN": "简体中文",
            "en": "English",
        }
        self.lang_var = tk.StringVar(master=root, value=get_language())

        self.cur_path = None
        self.sel_id = None
        self._viewer_win = None
        self._prompt_wizard = None
        self._phrase_panel = None
        self._stats_win = None
        self._about_win = None
        self._cur_bytes = None
        self._exit_hooks: list = []  # 主窗口退出前（销毁之前）执行的回调
        # 调试日志面板的行数上限：超过后裁到保留行数（完整日志在 debug.log）
        self._LOG_MAX_LINES = 2000
        self._LOG_KEEP_LINES = 1500
        self._log_lines = 0  # 调试日志 Text 的当前行数
        self.toasts = ToastManager(root)

        # Sidebar width（§41：持久化；§42：可折叠）
        self._sidebar_w = max(
            self._SIDEBAR_MIN,
            min(
                self._SIDEBAR_MAX,
                int(self.cfg.get("sidebar_width", self._SIDEBAR_DEF) or self._SIDEBAR_DEF),
            ),
        )
        self._sidebar_w_saved = self._sidebar_w
        self._sidebar_collapsed = False
        self.MAX_NICK_LEN = MAX_NICK_LEN
        self._sash_drag_x = None
        self._sash_drag_w = None

        # Batch state
        self._batch_total = 0
        self._batch_done = 0
        self._batch_params = None

        # Debounce jobs
        self._load_entry_job = None
        self._resize_timer = None

        self._build_menu()
        self._build()
        self._bind_hotkeys()
        self.root.after(50, lambda: self.sidebar._refresh_hist())
        self._update_status_bar_tokens()

        if self.cfg.get("show_wizard_on_start", True):
            root.after(300, self._open_wizard)
        # 启动后台检查更新（仅打包版；静默失败，仅提示绝不自动下载）
        root.after(4000, self._startup_update_check)

    # ── 转发属性（供 HistorySidebar / MainContent 通过 self.app.xxx 访问）──

    @property
    def pt(self):
        return self.content.pt

    @property
    def pv(self):
        return self.content.pv

    @property
    def szv(self):
        return self.content.szv

    @property
    def gb(self):
        return self.content.gb

    @property
    def stv(self):
        return self.content.stv

    @property
    def stl(self):
        return self.content.stl

    @property
    def _nb(self):
        return self.content._nb

    @property
    def _queue_panel(self):
        return self.content._queue_panel

    @property
    def _tag_filter(self):
        return self.sidebar._tag_filter

    @_tag_filter.setter
    def _tag_filter(self, value):
        self.sidebar._tag_filter = value

    @property
    def _fav_only(self):
        return self.sidebar._fav_only

    @_fav_only.setter
    def _fav_only(self, value):
        self.sidebar._fav_only = value

    # ── 薄委托方法（供侧栏/主区回调使用）─────────────────────────

    def _refresh_hist(self, load_all: bool = False, keep_scroll: bool = False):
        self.sidebar._refresh_hist(load_all, keep_scroll)

    def _refresh_tag_stats(self):
        self.content._refresh_tag_stats()

    def _refresh_tag_chips(self):
        self.sidebar._refresh_tag_chips()

    def _on_tag_filter_changed(self, tag: str):
        self.sidebar._set_tag_filter(tag)

    def _set_cmp_from_entry(self, e: dict):
        self.content._set_cmp_from_entry(e)

    # ── 意图方法（增量改进：提供语义化入口，保留 @property 兼容）──

    def _get_prompt_text(self) -> str:
        """Intent: read current prompt from input."""
        return self.content.pt.get("1.0", "end").strip()

    def _set_prompt_text(self, text: str) -> None:
        """Intent: write prompt to input."""
        self.content.pt.delete("1.0", "end")
        self.content.pt.insert("1.0", text)

    def _queue_current_prompt(self) -> None:
        """Intent: add current prompt to queue."""
        self._switch_to_queue_tab()
        self.content._queue_panel._add_from_app()

    @staticmethod
    def _display_title(e):
        nick = e.get("nickname") or ""
        if nick:
            return nick
        raw = e.get("prompt", "")
        return raw[:MAX_NICK_LEN] + ("…" if len(raw) > MAX_NICK_LEN else "")

    # ══════════════════════════════════════════════════════════
    #   快捷键
    # ══════════════════════════════════════════════════════════
    def _bind_hotkeys(self):
        r = self.root
        r.bind("<Control-Return>", lambda e: (self._gen(), "break")[1])
        r.bind("<Control-KP_Enter>", lambda e: (self._gen(), "break")[1])
        r.bind("<Control-s>", lambda e: self._save())
        r.bind("<Control-S>", lambda e: self._save())
        r.bind("<Control-e>", lambda e: self._export())
        r.bind("<Control-E>", lambda e: self._export())
        r.bind("<Control-o>", lambda e: self._open_viewer())
        r.bind("<Control-O>", lambda e: self._open_viewer())
        r.bind("<Control-r>", lambda e: self._gen())
        r.bind("<Control-backslash>", lambda e: self._toggle_sidebar())  # §42 折叠侧栏
        # §58 键盘工作流补全（输入焦点在文本控件时不劫持编辑键）
        r.bind("<Control-Shift-P>", lambda e: self._open_prompt_wizard())
        r.bind("<Control-Shift-p>", lambda e: self._open_prompt_wizard())
        # 菜单与控件标签宣称的快捷键此前只写了文字、没有绑定，
        # 按下毫无反应。这里补齐，使界面提示与实际行为一致。
        # Ctrl+B/L 在文本控件内是编辑键（光标后退、清行），必须走守卫版，
        # 否则用户在输入框里打字时会被弹窗打断。
        r.bind("<Control-p>", lambda e: self._open_prompt_wizard())
        r.bind("<Control-P>", lambda e: self._open_prompt_wizard())
        r.bind("<Control-b>", self._open_phrase_panel_guarded)
        r.bind("<Control-B>", self._open_phrase_panel_guarded)
        r.bind("<Control-l>", self._clr_log_guarded)
        r.bind("<Control-L>", self._clr_log_guarded)
        r.bind("<Control-q>", lambda e: self._switch_to_queue_tab())
        r.bind("<Control-Q>", lambda e: self._switch_to_queue_tab())
        r.bind("<Control-Key-2>", lambda e: self._switch_to_variant_tab())
        r.bind("<Escape>", self._esc_overlay)
        r.bind("<Delete>", self._delete_selected_guarded)
        r.bind("<Left>", lambda e: self._nav_history_guarded(e, -1))
        r.bind("<Right>", lambda e: self._nav_history_guarded(e, +1))
        r.bind("<Up>", lambda e: self._nav_history_guarded(e, -1))
        r.bind("<Down>", lambda e: self._nav_history_guarded(e, +1))
        r.bind("<Home>", self._nav_history_home)
        r.bind("<End>", self._nav_history_end)
        # 退出守卫：生成/队列进行中先确认（doc §18 守则同样适用于关窗）
        r.protocol("WM_DELETE_WINDOW", self._on_close_request)

    def _on_close_request(self) -> None:
        """主窗口关闭守卫：任务进行中先确认，防守护线程随窗口静默消失。"""
        if self._has_active_tasks() and not messagebox.askyesno(
            _("dlg_exit_busy_title"),
            _("dlg_exit_busy_body"),
            parent=self.root,
            icon="warning",
            default=messagebox.NO,
        ):
            return
        try:
            from services.logger import flush_logs

            flush_logs(1.0)  # 退出前尽量把已排队日志落盘
        except Exception:
            pass
        for hook in list(self._exit_hooks):
            try:
                hook()
            except Exception:
                pass  # 一个退出回调出错不能挡住关窗
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def add_exit_hook(self, hook) -> None:
        # 登记主窗口退出前（销毁之前）要执行的回调，例如写更新完成标记
        self._exit_hooks.append(hook)

    # ── Controllers delegate menu/settings/build ─────────────────────
    def _build_menu(self) -> None:
        """Delegated to MenuController."""
        self.menu_controller.build()

    # ══════════════════════════════════════════════════════════
    #   主框架
    # ══════════════════════════════════════════════════════════
    def _build(self):
        bar = tk.Frame(self.root, bg=C["acc"], height=scaled(self.root, 50))
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Label(bar, text=_("app_title"), font=F["title"], bg=C["acc"], fg="white").pack(side="left", padx=16)
        # 商业接口数量（与免费/付费同级展示）
        self._top_commercial_lbl = tk.Label(
            bar,
            text=_("status_commercial_count", n=0, total=len(COMMERCIAL_PROVIDERS)),
            font=F["body"],
            bg=C["acc"],
            fg=C["sub"],
        )
        self._top_commercial_lbl.pack(side="right", padx=(0, 16))
        # 分隔线
        tk.Frame(bar, bg=C["sash"], width=1).pack(side="right", fill="y", pady=10)
        # 付费接口数量
        self._top_paid_lbl = tk.Label(
            bar, text=_("status_paid_count", n=0, total=len(PAID_PROVIDERS)), font=F["body"], bg=C["acc"], fg=C["sub"]
        )
        self._top_paid_lbl.pack(side="right", padx=(4, 8))
        # 分隔线
        tk.Frame(bar, bg=C["sash"], width=1).pack(side="right", fill="y", pady=10)
        # 免费接口数量
        self._top_free_lbl = tk.Label(
            bar, text=_("status_free_count", n=0, total=len(FREE_PROVIDERS)), font=F["body"], bg=C["acc"], fg=C["warn"]
        )
        self._top_free_lbl.pack(side="right", padx=(4, 8))
        # 接口配置按钮（原位于主内容区接口状态栏，移至顶栏节省垂直空间）
        tk.Frame(bar, bg=C["sash"], width=1).pack(side="right", fill="y", pady=10)
        tk.Button(
            bar,
            text=_("btn_paid_config"),
            font=F["small_b"],
            bg=C["purple"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._open_paid_wizard,
        ).pack(side="right", padx=(0, 4), pady=8)
        tk.Button(
            bar,
            text=_("btn_free_config"),
            font=F["small_b"],
            bg=C["hl_deep"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._open_wizard,
        ).pack(side="right", padx=(0, 4), pady=8)

        self._body = tk.Frame(self.root, bg=C["bg"])
        self._body.pack(fill="both", expand=True)

        self._L = tk.Frame(self._body, bg=C["panel"])
        self.sidebar = HistorySidebar(self._L, self)

        self._sash = tk.Frame(self._body, bg=C["sash"], cursor="sb_h_double_arrow", width=self._SASH_W)
        self._sash.bind("<Enter>", self._sash_enter)
        self._sash.bind("<Leave>", self._sash_leave)
        self._sash.bind("<ButtonPress-1>", self._sash_start)
        self._sash.bind("<B1-Motion>", self._sash_move)
        self._sash.bind("<ButtonRelease-1>", self._sash_end)
        self._sash.bind("<Double-Button-1>", self._sash_reset)

        self._R = tk.Frame(self._body, bg=C["bg"])
        self.content = MainContent(self._R, self)

        self._body.bind("<Configure>", self._on_body_resize)
        self._place_panels()

    def _place_panels(self):
        bw = self._body.winfo_width()
        bh = self._body.winfo_height()
        if bw < 10:
            bw = 1380
        if bh < 10:
            bh = 870
        # 窗口变窄时按当前允许的上限收缩显示宽度，但不改写 _sidebar_w：
        # 那是用户选择的偏好值，窗口恢复宽度后应当回到原来的宽度。
        limit = self._max_sidebar_w()
        sw = max(self._SIDEBAR_MIN, min(limit, self._sidebar_w))
        if getattr(self, "_sidebar_collapsed", False):
            sw = self._sidebar_w  # 折叠态由 _toggle_sidebar 管理，不参与收缩
        self._L.place(x=0, y=0, width=sw, height=bh)
        self._sash.place(x=sw, y=0, width=self._SASH_W, height=bh)
        self._R.place(x=sw + self._SASH_W, y=0, width=bw - sw - self._SASH_W, height=bh)
        # <Configure> 在首次布局稳定前就会触发，事件里的宽度不是最终值。
        # 布局完成后主动复检一次自适应提示的可见性。
        try:
            self.content._on_tools_row_resize()
            self.content._on_preview_toolbar_resize()
        except Exception:
            pass
        pass  # deferred to _finish_resize

    def _on_body_resize(self, event):
        self._place_panels()  # immediate layout only
        if self._resize_timer:
            self.root.after_cancel(self._resize_timer)
        self._resize_timer = self.root.after(100, self._finish_resize)

    def _finish_resize(self):
        self._resize_timer = None
        self.sidebar._update_card_wraplength(self._sidebar_w)

    def _sash_enter(self, e):
        self._sash.config(bg=C["sash_hl"])

    def _sash_leave(self, e):
        if self._sash_drag_x is None:
            self._sash.config(bg=C["sash"])

    def _max_sidebar_w(self) -> int:
        """当前窗口下侧栏允许的最大宽度。

        侧栏上限不能是固定值：窗口缩到最小（1000px）时若侧栏仍可拖到
        600px，右侧工作区只剩 366px，生成行与预览工具栏的末尾控件会被
        裁掉，「🎨 生成」按钮完全不可见。这里按实际窗口宽度动态收缩，
        并保证不低于 SIDEBAR_MIN。
        """
        bw = self._body.winfo_width() if getattr(self, "_body", None) else 0
        if bw < 10:  # 布局尚未完成，退回窗口宽度
            try:
                bw = self.root.winfo_width()
            except Exception:
                bw = 0
        if bw < 10:
            return self._SIDEBAR_MAX
        return max(self._SIDEBAR_MIN, min(self._SIDEBAR_MAX, bw - self._CONTENT_MIN - self._SASH_W))

    def _sash_start(self, e):
        self._sash_drag_x = e.x_root
        self._sash_drag_w = self._sidebar_w
        if self._sidebar_collapsed:  # 拖动即视为重新展开
            self._sidebar_collapsed = False

    def _sash_move(self, e):
        if self._sash_drag_x is None:
            return
        self._sidebar_w = max(
            self._SIDEBAR_MIN, min(self._max_sidebar_w(), self._sash_drag_w + e.x_root - self._sash_drag_x)
        )
        # 拖动期间只做轻量布局（跳过卡片 wraplength 遍历），保证丝滑
        bw = self._body.winfo_width()
        bh = self._body.winfo_height()
        if bw < 10:
            bw = 1380
        if bh < 10:
            bh = 870
        sw = self._sidebar_w
        self._L.place(x=0, y=0, width=sw, height=bh)
        self._sash.place(x=sw, y=0, width=self._SASH_W, height=bh)
        self._R.place(x=sw + self._SASH_W, y=0, width=bw - sw - self._SASH_W, height=bh)

    def _sash_end(self, e):
        self._sash_drag_x = None
        self._sash_drag_w = None
        self._sash.config(bg=C["sash"])
        # 松手后补全 wraplength 更新并持久化宽度（§41）
        self.sidebar._update_card_wraplength(self._sidebar_w)
        self._persist_sidebar_width()

    def _sash_reset(self, e):
        """双击分隔条恢复默认宽度（§41）。"""
        # 默认宽随缩放系数实例化：用未缩放的常量在高 DPI 下会窄一截
        self._sidebar_w = self._SIDEBAR_DEF
        self._sidebar_collapsed = False
        self._place_panels()
        self.sidebar._update_card_wraplength(self._sidebar_w)
        self._persist_sidebar_width()

    def _persist_sidebar_width(self):
        try:
            self.cfg["sidebar_width"] = self._sidebar_w
            save_config(self.cfg)
        except Exception:
            pass

    def _toggle_sidebar(self):
        r"""Ctrl+\ 折叠/展开历史侧栏（§42）：折叠后工作区获得完整宽度。"""
        if self._sidebar_collapsed:
            self._sidebar_w = self._sidebar_w_saved
            self._sidebar_collapsed = False
        else:
            self._sidebar_w_saved = self._sidebar_w
            self._sidebar_w = 0
            self._sidebar_collapsed = True
        self._place_panels()
        self.sidebar._update_card_wraplength(self._sidebar_w)

    # ══════════════════════════════════════════════════════════
    #   加载历史条目 ── 根治版 v2
    #   彻底移除 _refresh_hist 调用，改用轻量 _update_sidebar_selection。
    #   原理：点击卡片只是"选中"，不涉及数据变化，无需重建整个列表。
    #   消灭了 viewer 的 update_idletasks() 与列表重建的竞态，
    #   从根本上杜绝"标题/信息消失"问题。
    # ══════════════════════════════════════════════════════════
    def _load_entry(self, e: dict):
        # ── 1. 立即更新界面状态（全部非破坏性操作）──────────────
        self.sel_id = e["id"]
        self.cur_path = e.get("image_path", "")
        self.content.pt.delete("1.0", "end")
        self.content.pt.insert("1.0", e["prompt"])
        self.content._show_file(self.cur_path)
        self._st(_("status_history_entry", ts=e["timestamp"], prov=e.get("provider", "")), "ok")

        # ── 2. 更新侧栏选中高亮（仅改两张卡片颜色，不重建任何 widget）
        self.sidebar._update_sidebar_selection(e["id"])

        # ── 3. 若查看器已打开，异步加载新图片（与选中高亮完全解耦）
        if self._viewer_win is not None and self.cur_path:
            snap = self.cur_path

            def _update_viewer():
                if self._viewer_win is not None:
                    try:
                        self._viewer_win.load_file(snap)
                    except tk.TclError:
                        self._viewer_win = None

            # after(50)：给 Tkinter 足够时间完成本次点击事件的所有内部处理
            self.root.after(50, _update_viewer)

    # ══════════════════════════════════════════════════════════
    #   状态栏 / 重置视图
    # ══════════════════════════════════════════════════════════
    def _st(self, msg: str, k: str = "ok"):
        m = {"ok": C["ok"], "warn": C["warn"], "hl": C["hl"], "err": C["neg_fg"]}
        self.content.stv.set(msg)
        self.content.stl.config(fg=m.get(k, C["ok"]))

    # ── §58 键盘工作流 ────────────────────────────────────────
    def _typing_focus(self) -> bool:
        """焦点在可编辑控件上时不拦截编辑类按键。"""
        try:
            w = self.root.focus_get()
        except Exception:
            return False
        return isinstance(w, (tk.Text, tk.Entry, ttk.Combobox, tk.Spinbox))

    def _esc_overlay(self, event=None):
        """Esc 关闭最上层覆盖窗口（查看器/提示词助手/词库）。"""
        for attr, win in (
            ("_viewer_win", self._viewer_win),
            ("_prompt_wizard", self._prompt_wizard),
            ("_phrase_panel", self._phrase_panel),
        ):
            if win is not None:
                try:
                    closer = getattr(win, "_on_close", None)
                    if callable(closer):
                        closer()
                    else:
                        win.destroy()
                except tk.TclError:
                    pass
                # 关闭回调可能被用户取消（如提示词助手正在生成/有未保存
                # 修改）；窗口仍存在时必须保留引用，否则下次会开出第二个窗口。
                try:
                    if win.winfo_exists():
                        return
                except tk.TclError:
                    pass
                if attr == "_viewer_win":
                    self._viewer_win = None
                setattr(self, attr, None)
                return

    def _delete_selected_guarded(self, event=None):
        if self._typing_focus():
            return
        if self.sel_id is not None:
            self.sidebar._del_entry(self.sel_id)

    def _open_phrase_panel_guarded(self, event=None):
        """Ctrl+B 打开词库；焦点在输入框时让给编辑键。"""
        if self._typing_focus():
            return
        self._open_phrase_panel()

    def _clr_log_guarded(self, event=None):
        """Ctrl+L 清空调试日志；焦点在输入框时让给编辑键。"""
        if self._typing_focus():
            return
        self._clr_log()

    def _nav_history_guarded(self, event=None, delta: int = 1, jump: str | None = None):
        """方向键/Home/End 在可见（过滤后）列表上移动选中并滚动入视。

        此前走未过滤的 get_all_entries(limit=500)：筛选态下会选中
        看不见的条目且列表不滚动，键盘导航形同盲走。
        """
        if self._typing_focus():
            return
        target = self.sidebar.navigate_selection(step=delta, jump=jump)
        if target is None:
            return
        entry = get_entry(target)
        if entry is not None:
            self._load_entry(entry)

    def _nav_history_home(self, event=None):
        self._nav_history_guarded(event, jump="home")

    def _nav_history_end(self, event=None):
        self._nav_history_guarded(event, jump="end")

    def _toast(self, msg: str, level: str = "info"):
        """瞬态通知（UIUX §64）：快捷确认走 toast，不长期占据状态栏。"""
        self.toasts.show(msg, level)

    def _update_char_count(self):
        # 转发给 MainContent，供 PhrasePanel 等外部调用刷新字符计数
        try:
            self.content._update_char_count()
        except Exception:
            pass

    def _reset_view(self):
        # 二次确认：重置会清空提示词草稿与筛选条件，不可用撤销恢复
        if not messagebox.askyesno(
            _("dlg_reset_view_title"),
            _("dlg_reset_view_body"),
            parent=self.root,
            icon="warning",
            default=messagebox.NO,
        ):
            return
        # 重置全部过滤状态，确保"重置视图"能恢复完整列表
        self.sidebar._tag_filter = ""
        self.sidebar._fav_only = False
        # 确认文案承诺清除搜索：不清关键字会让重置后列表仍被旧搜索过滤
        if self.sidebar.sv.get():
            self.sidebar.sv.set("")  # trace 会调度一次防抖刷新
            self.sidebar._cancel_search_timer()  # 下面统一刷新一次即可
        try:
            self.sidebar._btn_all.config(bg=C["acc"], fg="white")
            self.sidebar._btn_fav.config(bg=C["panel"], fg=C["text_secondary"])
            self.sidebar._refresh_tag_chips()
        except Exception:
            pass
        # 重置语义 = 回到初始态，提示词草稿一并清空
        self.content.pt.delete("1.0", "end")
        self._clear_preview_selection()
        self._refresh_hist()
        self._st(_("status_ready"), "ok")

    def _clear_preview_selection(self):
        """仅清理选中项关联的预览/对比状态。

        删除历史条目等场景使用：保留用户正在输入的提示词草稿、
        当前的筛选状态与滚动位置，避免一次删除造成连带工作丢失。
        """
        self.sel_id = self.cur_path = None
        self._cur_bytes = self.content._prev_orig = None
        self.content._prev_cv.delete("prev")
        self.content._prev_item = None
        self.content._prev_outline = None
        self.content._clear_compare()
        self.content._prev_cv.update_idletasks()
        cw = self.content._prev_cv.winfo_width() or 600
        ch = self.content._prev_cv.winfo_height() or 400
        self.content._prev_cv.itemconfig(self.content._prev_ph, text=_("preview_placeholder"))
        self.content._prev_cv.coords(self.content._prev_ph, cw // 2, ch // 2)

    # ══════════════════════════════════════════════════════════
    #   查看器
    # ══════════════════════════════════════════════════════════
    def _open_viewer(self):
        if self._cur_bytes is None and self.cur_path is None:
            messagebox.showinfo(_("dlg_tip"), _("dlg_need_generate_first"), parent=self.root)
            return
        if self._viewer_win is not None:
            try:
                self._viewer_win.lift()
                self._viewer_win.focus_force()
                return
            except tk.TclError:
                self._viewer_win = None
        self._viewer_win = ImageViewerWindow(self)
        if self._cur_bytes:
            self._viewer_win.load_bytes(self._cur_bytes, self.cur_path or "")
        elif self.cur_path and os.path.exists(self.cur_path):
            self._viewer_win.load_file(self.cur_path)

    def _push_to_viewer(self, data: bytes, path: str):
        if self._viewer_win is not None:
            try:
                self._viewer_win.load_bytes(data, path)
                self._viewer_win.lift()
                return
            except tk.TclError:
                self._viewer_win = None
        self._viewer_win = ImageViewerWindow(self)
        self._viewer_win.load_bytes(data, path)

    # ══════════════════════════════════════════════════════════
    #   词库 / 变体 / 助手
    # ══════════════════════════════════════════════════════════
    def _open_phrase_panel(self):
        if self._phrase_panel is not None:
            try:
                self._phrase_panel.lift()
                self._phrase_panel.focus_force()
                return
            except tk.TclError:
                self._phrase_panel = None
        self._phrase_panel = PhrasePanel(self)

    def _switch_to_variant_tab(self):
        self.content._nb.select(1)

    def _switch_to_queue_tab(self):
        self.content._nb.select(2)

    def _gen_variants(self) -> None:
        """Delegated to GenerationController."""
        self.gen_controller.generate_variants()

    def _on_variant_kept(self, entry: dict):
        """
        保留变体后刷新历史列表并自动预览。

        修复：
          · 接收 batch_panel 传来的完整 entry dict（含 id / image_path）。
          · 刷新历史列表后，自动选中并展示刚保留的图片，
            用户无需再次点击历史条目即可看到预览。
        """
        if self._load_entry_job is not None:
            try:
                self.root.after_cancel(self._load_entry_job)
            except Exception:
                pass
            self._load_entry_job = None

        def _do():
            self.sidebar._refresh_hist()
            self.sidebar._refresh_tag_chips()
            self.content._refresh_tag_stats()
            self._st(_("variant_kept"), "ok")

            # ── 自动预览刚保留的图片 ──────────────────────────────
            if not entry:
                return
            img_path = entry.get("image_path", "")
            if not img_path:
                return
            import os as _os

            if not _os.path.exists(img_path):
                self._log(f"⚠ 保留后找不到图片文件: {img_path}")
                return
            try:
                with open(img_path, "rb") as _fh:
                    data = _fh.read()
            except Exception as e:
                self._log(f"⚠ 读取保留图片失败: {e}")
                return
            # 更新主界面当前图片状态
            self.cur_path = img_path
            self._cur_bytes = data
            self.sel_id = entry.get("id")
            self.content._set_preview(data)
            # 高亮侧栏选中项（refresh 已建好 card，直接更新颜色即可）
            if self.sel_id:
                self.sidebar._update_sidebar_selection(self.sel_id)

        self.root.after(120, _do)

    def _open_prompt_wizard(self):
        if self._prompt_wizard is not None:
            try:
                self._prompt_wizard.lift()
                self._prompt_wizard.focus_force()
                return
            except tk.TclError:
                self._prompt_wizard = None
        self._prompt_wizard = PromptWizard(self)

    # ══════════════════════════════════════════════════════════
    #   配置向导
    # ══════════════════════════════════════════════════════════
    def _open_wizard(self):
        def on_save(new_cfg):
            self.cfg = new_cfg
            self._update_status_bar_tokens()

        w = getattr(self, "_free_wizard", None)
        if w is not None and w.winfo_exists():
            w.lift()
            w.focus_force()
            return
        self._free_wizard = ConfigWizard(self.root, self.cfg, on_save)

    def _open_paid_wizard(self):
        def on_save(new_cfg):
            self.cfg = new_cfg
            self._update_status_bar_tokens()

        w = getattr(self, "_paid_wizard", None)
        if w is not None and w.winfo_exists():
            w.lift()
            w.focus_force()
            return
        self._paid_wizard = PaidWizard(self.root, self.cfg, on_save)

    # ══════════════════════════════════════════════════════════
    #   ⚙ 设置
    # ══════════════════════════════════════════════════════════
    #   Settings & shortcuts (delegated to SettingsController) ───
    # ══════════════════════════════════════════════════════════
    def _show_shortcuts(self) -> None:
        self.settings_controller.show_shortcuts()

    def _open_app_settings(self) -> None:
        self.settings_controller.show_app_settings()

    # ══════════════════════════════════════════════════════════
    #   📊 统计看板  v2  —  GitHub 风格全年热力图 + 完整重设计
    # ══════════════════════════════════════════════════════════
    def _open_about(self):
        """Open the About window (lazy singleton)."""
        from ui.about_dialog import AboutDialog

        if self._about_win is None or not self._about_win.winfo_exists():
            self._about_win = AboutDialog(self)
        else:
            self._about_win.lift()
            self._about_win.focus_force()

    def _check_update_menu(self):
        """Menu entry: open About window and start the check right away."""
        self._open_about()
        if self._about_win is not None and self._about_win.winfo_exists():
            self._about_win.start_check()

    def _startup_update_check(self):
        """Background update check at startup: packaged builds only,
        throttled to once per 24h, fails silently and only toasts when a
        newer stable release exists (never auto-downloads)."""
        import threading as _threading

        from services.updater import state as _upd_state
        from services.updater import version as _upd_ver
        from services.updater.manifest import fetch_manifest

        if not _upd_ver.is_packaged() or not self.cfg.get("update_check_on_start", True):
            return
        if not _upd_state.should_auto_check():
            return

        def _worker():
            try:
                manifest = fetch_manifest(_upd_ver.get_current_version())
            except Exception:
                return  # silent: a failed startup check never disturbs
            _upd_state.mark_checked(manifest.version if manifest else None)
            if manifest is None or _upd_state.is_dismissed(manifest.version):
                return
            self.root.after(0, lambda: self._toast(_("update_toast_found", tag=manifest.tag), "info"))

        _threading.Thread(target=_worker, daemon=True, name="startup-update-check").start()

    def _has_active_tasks(self) -> bool:
        """True while a generation or a queue run is in flight.

        The update flow uses this to warn before exiting the app
        (doc §18: never silently interrupt running tasks).
        """
        # 主按钮在生成期间保持 normal（同一颗按钮兼作取消），
        # 在飞状态以控制器标志为准
        if getattr(self.gen_controller, "_running", False):
            return True
        try:
            if bool(getattr(self._queue_panel, "_running", False)):
                return True
        except Exception:
            pass
        # 批量变体同样是后台 daemon 线程：关窗/安装更新前必须一并守卫，
        # 否则在飞结果会随窗口静默丢失。
        try:
            if bool(getattr(self.content._batch_panel, "_running", False)):
                return True
        except Exception:
            pass
        return False

    def _show_stats(self):
        from ui.stats_dashboard import StatsDashboard

        # 懒单例：与其他覆盖窗口一致，避免重复堆叠
        if self._stats_win is None or not self._stats_win.winfo_exists():
            self._stats_win = StatsDashboard(self.root, self)
        else:
            self._stats_win.lift()
            self._stats_win.focus_force()

    # ══════════════════════════════════════════════════════════
    #   接口状态栏
    # ══════════════════════════════════════════════════════════
    def _update_status_bar_tokens(self):
        """根据当前自动发现的 Provider 注册表实时统计顶栏可用接口数。

        不再维护易过期的手写 key 列表：新增/移除 provider 或变更 category 后，
        PROVIDER_KEYS 与 FREE_PROVIDERS/PAID_PROVIDERS 会自动让数量同步更新。
        config_key 为 None 的接口（如 StableHorde 匿名模式）被视为始终可用；
        Pollinations 则额外遵从 pollinations_enabled 开关。
        """
        cfg = self.cfg

        def _is_available(name: str) -> bool:
            """Registry-driven availability (v7 display-name branches died with v8 stable IDs)."""
            required_keys = MULTI_KEY_PROVIDERS.get(name)
            if required_keys:
                # 多键接口（Cloudflare 双凭证）要求全部凭证就绪
                return all(str(cfg.get(k, "") or "").strip() for k in required_keys)
            if name == "pollinations":
                return bool(cfg.get("pollinations_enabled", True))
            key_name = PROVIDER_KEYS.get(name)
            if key_name is None or name in OPTIONAL_KEY_PROVIDERS:
                return True  # 无需 Key（如 StableHorde 匿名模式）
            return bool(str(cfg.get(key_name, "") or "").strip())

        free_count = sum(_is_available(name) for name in FREE_PROVIDERS)
        paid_count = sum(_is_available(name) for name in PAID_PROVIDERS)
        commercial_count = sum(_is_available(name) for name in COMMERCIAL_PROVIDERS)

        # ── 顶栏计数标签 ──────────────────────────────────────────
        self._top_free_lbl.config(
            text=_("status_free_count", n=free_count, total=len(FREE_PROVIDERS)),
            fg=C["ok"] if free_count else C["warn"],
        )
        self._top_paid_lbl.config(
            text=_("status_paid_count", n=paid_count, total=len(PAID_PROVIDERS)),
            fg=C["purple_soft"] if paid_count else C["sub"],
        )
        self._top_commercial_lbl.config(
            text=_("status_commercial_count", n=commercial_count, total=len(COMMERCIAL_PROVIDERS)),
            fg=C["chip_info_fg"] if commercial_count else C["sub"],
        )

    # ══════════════════════════════════════════════════════════
    #   日志
    # ══════════════════════════════════════════════════════════
    def _log(self, msg: str):
        # 界面日志与文件日志用同一份脱敏后的文本：请求 URL 里的凭证参数
        # 不能原样显示在窗口里
        msg = redact_url_secrets(msg)
        log_to_file(msg)

        def _a():
            safe_msg = msg.replace("\n", "\\n").replace("\r", "\\r")
            self.content.logt.configure(state="normal")
            self.content.logt.insert("end", f"[{datetime.now().strftime('%H:%M:%S')}] {safe_msg}\n")
            # 长会话/队列跑几百单后日志会无限增长，Text 控件越拖越卡：
            # 超出上限时丢掉最旧的一段（完整日志始终在 debug.log 里）
            self._log_lines += 1
            if self._log_lines > self._LOG_MAX_LINES:
                drop = self._log_lines - self._LOG_KEEP_LINES
                self.content.logt.delete("1.0", f"{drop + 1}.0")
                self._log_lines -= drop
            self.content.logt.see("end")
            self.content.logt.configure(state="disabled")

        try:
            self.root.after(0, _a)
        except tk.TclError:
            # 窗口已销毁：worker 线程收尾阶段的日志只落文件即可，
            # 不能让 after() 的 TclError 反向打断取消/清理流程。
            pass

    def _clr_log(self):
        self.content.logt.configure(state="normal")
        self.content.logt.delete("1.0", "end")
        self.content.logt.configure(state="disabled")
        self._log_lines = 0

    # ══════════════════════════════════════════════════════════
    #   单张图片生成 (delegated to GenerationController) ─────────
    # ══════════════════════════════════════════════════════════
    def _gen(self, event=None) -> None:
        self.gen_controller.generate(event)

    def _ok(self, data: bytes, path: str, prov: str, after_cancel: bool = False) -> None:
        """单张生成成功回调：恢复按钮、刷新预览/历史/查看器。

        b8dd17b 重构中误删导致生成成功后界面不更新，按原实现恢复。
        after_cancel：请求在用户取消生效前已完成——结果照常保存，但状态栏
        如实说明，不把它显示成一次正常的成功。
        """
        self.content.pb.stop()  # 进度条常驻占位：只停动画，不撤下
        self.content.gb.config(state="normal", text=_("btn_generate"))
        self.cur_path = path
        self._cur_bytes = data
        self.content._set_preview(data)
        # 查看器仅在已打开时同步刷新：首次成功不再强行弹第二个窗口抢焦点
        if self._viewer_win is not None:
            self._push_to_viewer(data, path)
        key = "status_success_after_cancel" if after_cancel else "status_success"
        self._st(_(key, prov=prov), "ok" if not after_cancel else "warn")
        self._log(f"✓ 成功 provider={prov}")
        self._batch_params = None
        self._refresh_hist()
        self._refresh_tag_stats()
        # 新作品落选中态：与变体保留路径行为一致，"当前是哪张"一目了然
        try:
            for e in get_all_entries(limit=5):
                if e.get("image_path") == path:
                    self.sel_id = e["id"]
                    self.sidebar._update_sidebar_selection(e["id"])
                    break
        except Exception:
            pass

    def _err(self, err, friendly: str | None = None) -> None:
        """Handle generation error (kept in App for UI state access).

        err 可为字符串或 ProviderError 实例：类型化错误优先按 code
        取文案（不再做字符串嗅探）；friendly 为调用方已归类的文案，
        直接展示。未命中任何归类时降级为通用失败提示，原始多行详情
        只进调试日志，不再把整段 provider 堆栈塞进单行状态栏。

        呈现分三层：
          · 状态栏：一句归类概述（用户第一眼）；
          · 调试日志：format_error_record 结构化记录
            （code/provider/detail/next，可定位可检索）；
          · 弹窗：按错误码触发（配置类→配置指引弹窗），正文带
            「下一步」指引——不再按消息子串嗅探，也不弹给纯网络类错误。
        """
        self.content.gb.config(state="normal", text=_("btn_generate"))
        self.content.pb.stop()
        self._batch_params = None

        err_text = str(err)
        if friendly is None and isinstance(err, ProviderError):
            key = _CODE_MSG_KEYS.get(err.code)
            if key:
                friendly = _(key)
            elif err.code == "not_configured" and err_text:
                friendly = err_text
        if friendly is None:
            if (
                isinstance(err, requests.exceptions.Timeout)
                or "timeout" in err_text.lower()
                or "timed out" in err_text.lower()
            ):
                friendly = _("err_timeout")
            elif isinstance(err, requests.exceptions.ConnectionError) or "connection" in err_text.lower():
                friendly = _("err_connection")
            elif "429" in err_text or "rate limit" in err_text.lower():
                friendly = _("err_rate_limit")
            elif "401" in err_text or "403" in err_text:
                friendly = _("err_api_key")
            elif "402" in err_text or _("err_balance_word") in err_text or "balance" in err_text.lower():
                friendly = _("err_balance")
            else:
                friendly = _("status_failed")

        self._st(f"❌ {friendly}", "hl")
        # 结构化日志：ProviderError 走 code/provider/detail/next 记录；
        # 普通异常走 unhandled 记录——日志里始终有「下一步」可循。
        try:
            from services.generation.errors import format_error_record

            self._log(f"✗ {format_error_record(err)}")
        except Exception:
            self._log(f"✗ {err_text}")
        cw = self.content._prev_cv.winfo_width() or 600
        ch = self.content._prev_cv.winfo_height() or 400
        self.content._prev_cv.itemconfig(self.content._prev_ph, text=_("preview_error"))
        self.content._prev_cv.coords(self.content._prev_ph, cw // 2, ch // 2)

        # 弹窗按错误码触发（_DIALOG_CODES）：需离开应用处理的类型才
        # 打断；标题按错误类别分族（配置/鉴权/额度），避免额度耗尽的
        # 用户看到「需要配置 API Key」的矛盾标题；指引文案按语言解析
        # （err_next_<code> 键表），缺失时回落 errors 层的 zh-CN 单语值。
        if isinstance(err, ProviderError) and err.code in _DIALOG_CODES:
            next_key = f"err_next_{err.code}"
            next_text = _(next_key) if next_key in STRINGS else err.next_step
            body = f"{err_text[:200]}\n\n{next_text}".strip()
            title_key = {
                "not_configured": "dlg_err_title_config",
                "auth_failed": "dlg_err_title_auth",
                "quota_exhausted": "dlg_err_title_quota",
            }.get(err.code, "dlg_err_title_config")  # 码表扩容未跟标题时回落配置类
            self.root.after(
                100,
                lambda: messagebox.showwarning(_(title_key), _("dlg_err_body", err=body), parent=self.root),
            )

    def _cancelled(self) -> None:
        """单图生成被用户取消：恢复控件并提示（与 _err 同构的收尾）。"""
        self.content.gb.config(state="normal", text=_("btn_generate"))
        self.content.pb.stop()
        self._batch_params = None
        self._st(_("status_cancelled"), "warn")
        self._log("⏹ " + _("status_cancelled"))

    def _export(self):
        """导出历史记录（图片副本 + HTML 记录本）到用户选择的目录。"""
        d = filedialog.askdirectory(title=_("export_choose_dir"))
        if not d:
            return
        items = get_all_entries()
        out = os.path.join(d, _("export_dir_prefix") + datetime.now().strftime("%Y%m%d_%H%M%S"))
        try:
            os.makedirs(out, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(_("dlg_tip"), _("export_failed", err=str(exc)[:200]), parent=self.root)
            return

        def _copy_worker():
            for i, e in enumerate(items, 1):
                p = e.get("image_path", "")
                if p and os.path.exists(p):
                    try:
                        shutil.copy2(p, os.path.join(out, f"{i:03d}_{os.path.basename(p)}"))
                    except OSError as exc:
                        # 单张图片缺失/被占用不应让整次导出线程静默中断
                        self._log(f"⚠ 导出图片失败: {os.path.basename(p)}: {exc}")
            try:
                self.root.after(0, lambda: self._finish_export(out, items))
            except (tk.TclError, RuntimeError):
                pass  # 应用已关闭：导出结果无处呈现，静默结束

        threading.Thread(target=_copy_worker, daemon=True).start()
        self._st(_("status_exporting"), "warn")

    def _finish_export(self, out: str, items: list):
        rows = ""
        for i, e in enumerate(items, 1):
            # 文件名可能来自旧版导入/手工整理，插入 HTML 属性前必须转义
            ib = html.escape(os.path.basename(e.get("image_path", "")), quote=True)
            it = f'<img src="{i:03d}_{ib}" style="max-width:260px;border-radius:6px">' if ib else _("export_no_image")
            title = html.escape(App._display_title(e), quote=True)
            tags = e.get("tags", "") or ""
            tag_html = "".join(
                f'<span style="background:{tag_color(t)};color:white;'
                f'padding:2px 6px;border-radius:3px;font-size:11px;margin-right:4px">'
                f"{html.escape(t, quote=True)}</span>"
                for t in tags.split(",")
                if t.strip()
            )
            rows += (
                f"<tr><td style='color:#888;font-size:11px'>{html.escape(str(e.get('timestamp', '')), quote=True)}</td>"
                f"<td><b>{title}</b>{('<br>' + tag_html) if tag_html else ''}"
                f"<br><span style='color:#aaa;font-size:10px'>{html.escape(e['prompt'], quote=True)}</span><br>"
                f"<span style='color:#f0a500;font-size:11px'>{html.escape(e.get('translated', ''), quote=True)}</span></td>"
                f"<td style='color:#4ecca3;font-size:11px'>{html.escape(e.get('provider', ''), quote=True)}</td>"
                f"<td>{'⭐' if e.get('favorited') else ''}</td>"
                f"<td>{it}</td></tr>"
            )
        html_str = (
            f"<!DOCTYPE html><html lang='zh'><head><meta charset='UTF-8'>"
            f"<title>{_('export_html_title')}</title>"
            f"<style>body{{font-family:Arial;background:#1a1a2e;color:#eaeaea;padding:24px}}"
            f"h1{{color:#e94560}}table{{width:100%;border-collapse:collapse}}"
            f"th{{background:#0f3460;padding:10px;text-align:left}}"
            f"td{{border-bottom:1px solid #2a3a5a;padding:10px;vertical-align:top}}"
            f"tr:hover{{background:#16213e}}</style>"
            f"</head><body><h1>{_('export_html_heading')}</h1>"
            f"<p>{len(items)}{_('export_html_count')} · {datetime.now().strftime('%Y-%m-%d %H:%M')}</p>"
            f"<table><tr><th>{_('export_html_col_time')}</th><th>{_('export_html_col_prompt')}</th><th>{_('export_html_col_provider')}</th>"
            f"<th>{_('export_html_col_favorite')}</th><th>{_('export_html_col_image')}</th></tr>{rows}</table></body></html>"
        )
        try:
            with open(os.path.join(out, _("export_html_filename")), "w", encoding="utf-8") as fh:
                fh.write(html_str)
        except OSError as exc:
            messagebox.showerror(_("dlg_tip"), _("export_failed", err=str(exc)[:200]), parent=self.root)
            self._st(_("status_failed"), "hl")
            return
        self._st(_("status_ready"), "ok")
        messagebox.showinfo(_("dlg_export_done"), _("dlg_export_done_body", n=len(items), out=out), parent=self.root)

    def _save(self):
        if not self.cur_path or not os.path.exists(self.cur_path):
            messagebox.showwarning(_("dlg_tip"), _("dlg_no_image_body"), parent=self.root)
            return
        d = filedialog.asksaveasfilename(
            defaultextension=".png",
            filetypes=[("PNG", "*.png"), ("JPEG", "*.jpg"), (_("filetype_all"), "*.*")],
            initialfile=os.path.basename(self.cur_path),
        )
        if d:
            try:
                with Image.open(self.cur_path) as img:
                    # 复用查看器的格式选择 + 原子写入：直接 save 到 .jpg
                    # 会把 PNG 字节塞进 jpg 文件名，且失败会留下半截文件。
                    ImageViewerWindow._save_to_path(img, d)
            except Exception as exc:
                messagebox.showerror(_("dlg_tip"), _("viewer_save_failed", err=str(exc)[:200]), parent=self.root)
                return
            messagebox.showinfo(_("dlg_export_done"), f"{_('dlg_saved_body')}{d}", parent=self.root)

    def _copy_path(self):
        if self.cur_path:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.cur_path)
            self._toast(_("path_copied"), "success")
