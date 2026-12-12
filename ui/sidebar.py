"""
ui/sidebar.py — History sidebar extracted from App  v5.1
─────────────────────────────────────────────────
"""

import os
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import ImageTk
from config.fonts import F
from config.ui_geometry import scaled
from config.theme import DARK_THEME as C, tag_color
from ui.icons import glyph, icon_font
from config.i18n import _
from services.providers import provider_id_for
from services.phrase_library import MY_PHRASES_CATEGORY, add_custom_phrase
from data.repository import (
    get_all_entries,
    get_all_tags,
    count_entries,
    get_entries_keyset,
    update_tags,
    rename_entry,
    toggle_favorite,
    delete_entry,
    clear_all_entries,
)
from ui.app_protocol import SidebarProtocol
from ui.history.thumbnail import ThumbnailLoader
from ui.tooltip import DELAY_MS as TIP_DELAY_MS
from ui.tooltip import attach_tooltip
from ui.tooltip import FADE_FRAME_MS, FADE_FRAMES, fade_alpha

THUMB_SIZE = 90


# ══════════════════════════════════════════════════════════════
#   Fix-1: 平滑淡入气泡提示
# ══════════════════════════════════════════════════════════════
class _Tooltip:
    """
    鼠标悬停气泡提示（类级 Toplevel 单例）。
    · 延迟与淡入参数见 ui/tooltip.py（与词条库提示共用一套）
    · 所有实例共享一个 Toplevel 窗口，避免每次 hover 创建/销毁 Toplevel
    · 100 张卡片 × 5 个按钮 = 500 实例，但只有 1 个 Toplevel 对象
    """

    _tip_win: tk.Toplevel | None = None  # 共享 Toplevel 单例
    _tip_lbl: tk.Label | None = None  # 共享文本标签
    _active: "_Tooltip | None" = None  # 当前正在显示的实例

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = TIP_DELAY_MS):
        self._w = widget
        self._text = text
        self._delay = delay_ms
        self._job = None
        self._alpha = 0.0
        self._fade_step = 0
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._cancel, add="+")
        widget.bind("<ButtonPress>", self._cancel, add="+")

    def _schedule(self, _=None):
        self._cancel_job()
        self._job = self._w.after(self._delay, self._show)

    def _cancel(self, _=None):
        self._cancel_job()
        if _Tooltip._active is self:
            _Tooltip._hide_shared()

    def _cancel_job(self):
        if self._job:
            try:
                self._w.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    @classmethod
    def _hide_shared(cls):
        cls._active = None
        if cls._tip_win:
            try:
                cls._tip_win.wm_attributes("-alpha", 0.0)
            except Exception:
                pass

    def _show(self):
        self._job = None
        _Tooltip._active = self
        try:
            wx = self._w.winfo_rootx() + 4
            wy = self._w.winfo_rooty() + self._w.winfo_height() + 6

            # 懒初始化共享 Toplevel（整个 sidebar 生命周期只创建一次）
            if _Tooltip._tip_win is None or not _Tooltip._tip_win.winfo_exists():
                win = tk.Toplevel(self._w)
                win.wm_overrideredirect(True)
                win.wm_attributes("-topmost", True)
                try:
                    win.wm_attributes("-alpha", 0.0)
                except Exception:
                    pass
                frm = tk.Frame(win, bg=C["chip_info_bg"], highlightbackground=C["sash_hl"], highlightthickness=1)
                frm.pack()
                lbl = tk.Label(frm, font=F["small"], bg=C["chip_info_bg"], fg=C["text"], padx=9, pady=5)
                lbl.pack()
                _Tooltip._tip_win = win
                _Tooltip._tip_lbl = lbl

            _Tooltip._tip_lbl.config(text=self._text)
            _Tooltip._tip_win.wm_geometry(f"+{wx}+{wy}")
            try:
                _Tooltip._tip_win.wm_attributes("-alpha", 0.0)
            except Exception:
                pass
            _Tooltip._tip_win.lift()

            self._alpha = 0.0
            self._fade_step = 0
            self._fade_in()
        except Exception:
            _Tooltip._active = None

    def _fade_in(self):
        if _Tooltip._active is not self or _Tooltip._tip_win is None:
            return
        self._alpha = fade_alpha(self._fade_step)
        try:
            _Tooltip._tip_win.wm_attributes("-alpha", self._alpha)
        except Exception:
            _Tooltip._active = None
            return
        if self._fade_step < FADE_FRAMES - 1:
            self._fade_step += 1
            self._w.after(FADE_FRAME_MS, self._fade_in)


# ══════════════════════════════════════════════════════════════
class HistorySidebar:
    """History sidebar panel extracted from App."""

    def __init__(self, parent: tk.Frame, app: SidebarProtocol):
        self.app = app
        self.parent = parent

        self._thumbs: dict = {}
        self._fav_only = False
        self._inline_frame = None
        self._ctx_menu: tk.Menu | None = None  # 共享右键菜单单例

        self._tag_filter = ""
        self._hist_gen = 0
        self._card_widgets: dict = {}
        self._scroll_widgets = set()
        self._search_timer = None
        self._filter_timer = None
        self._wheel_acc = 0.0
        self._thumb_loader = ThumbnailLoader(app.root, workers=4)
        # 增量物化队列：gen → 待物化条目；调度标志记录已排程的代号，防同一代号重复排程
        self._pending: dict[int, list] = {}
        self._mater_scheduled = 0  # 0 = 当前无排程
        # 「加载更多」按钮：等该代号的分批队列排空后再排到整页卡片末尾
        self._more_pending: tuple[int, int] | None = None
        # 宿主 Frame 销毁时关闭加载器，避免常驻线程泄漏
        parent.bind("<Destroy>", self._on_parent_destroy, add="+")

        self._build(parent)

    def _on_parent_destroy(self, event):
        if event.widget is self.parent:
            self._thumb_loader.shutdown()

    # ══════════════════════════════════════════════════════════
    #   侧栏构建
    # ══════════════════════════════════════════════════════════
    def _build(self, L):
        lh = tk.Frame(L, bg=C["acc"])
        lh.pack(fill="x")
        tk.Label(lh, text="📒 " + _("menu_history").strip(), font=F["btn"], bg=C["acc"], fg="white").pack(
            side="left", padx=10, pady=8
        )
        tk.Button(
            lh,
            text=_("btn_export"),
            bg=C["hl_deep"],
            fg="white",
            bd=0,
            font=F["body"],
            padx=8,
            pady=2,
            cursor="hand2",
            command=self.app._export,
        ).pack(side="right", padx=8, pady=8)

        sf = tk.Frame(L, bg=C["panel"], pady=2)
        sf.pack(fill="x", padx=6)
        self.sv = tk.StringVar()

        def _on_search(*_):
            self._cancel_search_timer()

            def _fire_search():
                self._search_timer = None
                q = self.sv.get().strip()
                # 查询变化 → 回到顶部；查询未变 → 保持滚动锚点
                keep = q == getattr(self, "_last_search", None)
                self._last_search = q
                self.app._refresh_hist(keep_scroll=keep)

            self._search_timer = self.app.root.after(250, _fire_search)

        self.sv.trace("w", _on_search)
        _srf = tk.Frame(sf, bg=C["entry"], highlightbackground=C["ok"], highlightthickness=1)
        _srf.pack(fill="x", padx=2, pady=(4, 4))
        # P0-08: 清除搜索按钮（有输入时显示）
        _clr_btn = tk.Button(
            _srf,
            text=glyph("close"),
            font=icon_font(9),
            bd=0,
            bg=C["entry"],
            fg=C["sub"],
            cursor="hand2",
            padx=4,
            command=self._clear_search,
        )
        _clr_btn.pack(side="right", padx=(0, 4))
        attach_tooltip(_clr_btn, "tip_clear_search")
        _sre = tk.Entry(
            _srf,
            textvariable=self.sv,
            bg=C["entry"],
            fg=C["text"],
            insertbackground="white",
            font=F["body"],
            bd=0,
            relief="flat",
        )
        _sre.pack(fill="x", ipady=5, padx=2)
        _sre.bind("<FocusIn>", lambda _: _srf.config(highlightbackground=C["entry"]), add="+")
        _sre.bind("<FocusOut>", lambda _: _srf.config(highlightbackground=C["ok"]), add="+")

        # 占位符覆盖层：place() 在 Entry 上方，输入内容或获焦时隐藏（不影响 sv）
        _ph_lbl = tk.Label(
            _srf, text=_("search_placeholder"), font=F["body"], bg=C["entry"], fg=C["text_muted"], bd=0, padx=6
        )
        _ph_lbl.place(x=2, y=0, relheight=1.0)
        # 点击占位符文字也能获焦到输入框
        _ph_lbl.bind("<Button-1>", lambda _: _sre.focus_set())

        def _upd_ph(*_):
            if self.sv.get():
                _ph_lbl.place_forget()
                _clr_btn.pack(side="right", padx=(0, 4))
            else:
                _ph_lbl.place(x=2, y=0, relheight=1.0)
                _clr_btn.pack_forget()

        _sre.bind("<FocusIn>", lambda _: _ph_lbl.place_forget(), add="+")
        _sre.bind("<FocusOut>", lambda _: _upd_ph(), add="+")
        self.sv.trace("w", _upd_ph)
        _upd_ph()  # 启动时空查询：隐藏 ✕，避免暗示存在筛选

        flt = tk.Frame(L, bg=C["panel"])
        flt.pack(fill="x", padx=6, pady=(0, 2))
        self._btn_all = tk.Button(
            flt,
            text=_("btn_show_all"),
            font=F["small_b"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=10,
            pady=3,
            cursor="hand2",
            relief="flat",
            command=self._filter_all,
        )
        self._btn_all.pack(side="left", padx=(0, 4))
        self._btn_fav = tk.Button(
            flt,
            text=_("btn_favorites_only"),
            font=F["small_b"],
            bg=C["panel"],
            fg=C["text_secondary"],
            bd=0,
            padx=10,
            pady=3,
            cursor="hand2",
            relief="flat",
            command=self._filter_fav,
        )
        self._btn_fav.pack(side="left")

        # P0-08: 筛选状态条 —— 让当前过滤条件显式可见，无需用户猜测
        self._filter_status = tk.Frame(flt, bg=C["panel"])
        self._filter_status_lbl = tk.Label(self._filter_status, text="", font=F["small"], bg=C["panel"], fg=C["sub"])
        self._filter_status_lbl.pack(side="left", padx=(8, 2))
        tk.Button(
            self._filter_status,
            text="✕ " + _("btn_clear_filter"),
            font=F["tiny_b"],
            bg=C["panel"],
            fg=C["neg_fg"],
            bd=0,
            cursor="hand2",
            command=self._clear_filters,
        ).pack(side="left")

        self._tag_bar_outer = tk.Frame(L, bg=C["panel"])
        self._tag_bar_outer.pack(fill="x", padx=6, pady=(0, 3))
        self._tag_bar_lbl = tk.Label(
            self._tag_bar_outer, text=_("btn_tag") + ":", font=F["small"], bg=C["panel"], fg=C["sub"]
        )
        self._tag_bar_inner = tk.Frame(self._tag_bar_outer, bg=C["panel"])
        self.app.root.after(150, self._refresh_tag_chips)

        # 底部按钮先于历史列表占位：窗口不够高时被压缩的应是列表，
        # 而不是「重置 / 清空历史」这两个按钮（它们排在列表之后 pack）
        bottom = tk.Frame(L, bg=C["panel"])
        bottom.pack(side="bottom", fill="x")
        hf2 = tk.Frame(L, bg=C["panel"])
        hf2.pack(fill="both", expand=True, padx=2, pady=2)
        self.hc = tk.Canvas(hf2, bg=C["panel"], bd=0, highlightthickness=0)
        sb = ttk.Scrollbar(hf2, orient="vertical", command=self.hc.yview)
        self.hc.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.hc.pack(side="left", fill="both", expand=True)
        self.hi = tk.Frame(self.hc, bg=C["panel"])
        self._hw = self.hc.create_window((0, 0), window=self.hi, anchor="nw")
        self.hi.bind("<Configure>", lambda e: self.hc.configure(scrollregion=self.hc.bbox("all")))
        self.hc.bind("<Configure>", lambda e: self.hc.itemconfig(self._hw, width=e.width))
        self._scroll_widgets = set()
        self._bind_scroll(self.hc)
        self._bind_scroll(self.hi)

        tk.Button(
            bottom,
            text=_("btn_reset"),
            bg=C["acc"],
            fg=C["text"],
            bd=0,
            pady=5,
            font=F["body"],
            cursor="hand2",
            command=self.app._reset_view,
        ).pack(fill="x", padx=6, pady=(0, 3))
        tk.Button(
            bottom,
            text=_("btn_clear_history"),
            bg=C["neg_bg"],
            fg=C["hl"],
            bd=0,
            pady=5,
            font=F["body"],
            cursor="hand2",
            command=self._clear_hist,
        ).pack(fill="x", padx=6, pady=(0, 6))

    def _refresh_tag_chips(self):
        # 构造时挂的 after(150) 可能在宿主已销毁后才到点（测试/极速关闭）
        if not self._tag_bar_inner.winfo_exists():
            return
        for w in self._tag_bar_inner.winfo_children():
            w.destroy()
        tags = get_all_tags()
        if not tags:
            self._tag_bar_lbl.pack_forget()
            self._tag_bar_inner.pack_forget()
            return
        self._tag_bar_lbl.pack(side="left", padx=(0, 4))
        self._tag_bar_inner.pack(side="left", fill="x", expand=True)
        all_active = self._tag_filter == ""
        tk.Button(
            self._tag_bar_inner,
            text=_("btn_show_all"),
            font=F["tiny_b"],
            bg=C["hl_deep"] if all_active else C["acc"],
            fg="white",
            bd=0,
            padx=6,
            pady=2,
            cursor="hand2",
            command=lambda: self._set_tag_filter(""),
        ).pack(side="left", padx=(0, 2), pady=2)
        for tag in tags[:8]:
            active = self._tag_filter == tag
            bg = tag_color(tag)
            tk.Button(
                self._tag_bar_inner,
                text=tag,
                font=F["tiny_b"],
                bg=bg if active else C["acc"],
                fg="white",
                bd=0,
                padx=6,
                pady=2,
                cursor="hand2",
                command=lambda t=tag: self._set_tag_filter(t),
            ).pack(side="left", padx=(0, 2), pady=2)

    def _set_tag_filter(self, tag: str):
        self._tag_filter = tag
        self._refresh_tag_chips()
        self._update_filter_status()
        self._debounced_refresh()

    def _bind_scroll(self, widget):
        if widget in self._scroll_widgets:
            return
        self._scroll_widgets.add(widget)
        # P0-06: 统一滚动事件处理（Windows MouseWheel / X11 Button-4/5）
        widget.bind("<MouseWheel>", self._on_wheel, add="+")
        widget.bind("<Button-4>", self._on_btn45, add="+")
        widget.bind("<Button-5>", self._on_btn45, add="+")

    def _on_wheel(self, event):
        # Windows：delta 是 120 的倍数（高精度滚轮/触摸板可能更小）。
        # 小步长累积成整行滚动，避免高频小 delta 丢帧。
        self._wheel_acc += -event.delta / 120.0
        units = int(self._wheel_acc)
        if units:
            self._wheel_acc -= units
            self.hc.yview_scroll(units, "units")

    def _on_btn45(self, event):
        self.hc.yview_scroll(-1 if event.num == 4 else 1, "units")

    # ── 搜索 / 筛选清除（P0-08）─────────────────────────────
    # 取消尚未触发的搜索防抖刷新（定时器已到点时静默忽略）
    def _cancel_search_timer(self):
        timer, self._search_timer = self._search_timer, None
        if timer is not None:
            try:
                self.app.root.after_cancel(timer)
            except tk.TclError:
                pass

    def _clear_search(self):
        # sv 的 trace 会为这次写入排一次 250ms 防抖刷新；不取消的话它与
        # 下面的 150ms 刷新相隔 100ms 先后到达，整页卡片被连续重建两遍
        self.sv.set("")
        self._cancel_search_timer()
        self._last_search = ""  # 查询已变：下次输入同一关键词应回到顶部
        self._debounced_refresh()

    def _clear_filters(self):
        self._fav_only = False
        self._tag_filter = ""
        self._btn_all.config(bg=C["acc"], fg="white")
        self._btn_fav.config(bg=C["panel"], fg=C["text_secondary"])
        self._refresh_tag_chips()
        self._update_filter_status()
        self._debounced_refresh()

    def _update_filter_status(self):
        """根据当前过滤状态显隐状态条（收藏 / 标签）。"""
        parts = []
        if self._fav_only:
            parts.append(_("btn_favorites_only"))
        if self._tag_filter:
            parts.append("#" + self._tag_filter)
        if parts:
            self._filter_status_lbl.config(text=_("filter_viewing", filters=" · ".join(parts)))
            self._filter_status.pack(side="left", padx=(6, 0))
        else:
            self._filter_status.pack_forget()

    def _update_card_wraplength(self, _sidebar_w: int):
        wl = max(80, _sidebar_w - THUMB_SIZE - 44)
        try:
            for card in self.hi.winfo_children():
                for inn in card.winfo_children():
                    for right in inn.winfo_children():
                        for lbl in right.winfo_children():
                            if isinstance(lbl, tk.Label):
                                lbl.config(wraplength=wl)
        except Exception:
            pass

    def _card_wraplength(self, _sidebar_w: int):
        return max(80, _sidebar_w - THUMB_SIZE - 44)

    # ── 防抖刷新 ─────────────────────────────────────────────
    def _debounced_refresh(self):
        if self._filter_timer:
            self.app.root.after_cancel(self._filter_timer)
        self._filter_timer = self.app.root.after(150, self._do_refresh)

    def _do_refresh(self):
        self._filter_timer = None
        self.app._refresh_hist(keep_scroll=True)
        self.app._refresh_tag_stats()

    def _filter_all(self):
        self._fav_only = False
        self._tag_filter = ""  # ← Bug4 修复：清除标签过滤器
        self._btn_all.config(bg=C["acc"], fg="white")
        self._btn_fav.config(bg=C["panel"], fg=C["text_secondary"])
        self._refresh_tag_chips()  # ← 同步刷新标签栏高亮状态
        self._update_filter_status()
        self._debounced_refresh()

    def _filter_fav(self):
        self._fav_only = True
        self._btn_fav.config(bg=C["star_on"], fg=C["bg"])
        self._btn_all.config(bg=C["panel"], fg=C["sub"])
        self._update_filter_status()
        self._debounced_refresh()

    # ══════════════════════════════════════════════════════════
    #   历史卡片
    # ══════════════════════════════════════════════════════════
    # ── 增量物化（PERF-HIST-001）─────────────────────────────
    # 满页 100 卡 × ~15 widgets 曾在一次同步循环里全部重建：
    # 搜索防抖、筛选切换、启动刷新都会卡住主线程一整段。
    # 现在只同步物化首批（填满视口），其余经 after 分批追加，
    # 每批之间归还事件循环，输入/滚动永不阻塞。
    _MATER_FIRST = 12  # 首批：约一屏可见量
    _MATER_BATCH = 8  # 后续每批

    def _materialize(self, gen: int, items: list, prio_offset: int = 0) -> None:
        """同步物化首批，其余入队等待分批追加。"""
        if gen != self._hist_gen:
            return
        first, rest = items[: self._MATER_FIRST], items[self._MATER_FIRST :]
        for i, e in enumerate(first):
            self._card(e, gen, prio=prio_offset + i)
        if rest:
            self._pending[gen] = self._pending.get(gen, []) + rest
            self._schedule_materialize(gen)

    def _schedule_materialize(self, gen: int) -> None:
        # 标志必须带代号：只记布尔的话，新刷新恰好落在上一代的分批链
        # 中间时，它的队列会被塞进 _pending 却再也没有人来调度
        if self._mater_scheduled == gen:
            return
        self._mater_scheduled = gen
        self.app.root.after(1, lambda: self._drain_pending(gen))

    def _drain_pending(self, gen: int) -> None:
        """物化下一批；gen 过期（期间又刷新）则整队作废。"""
        if self._mater_scheduled == gen:
            self._mater_scheduled = 0
        if gen != self._hist_gen:
            self._pending.pop(gen, None)
            return
        queue = self._pending.get(gen)
        if queue:
            batch, queue[:] = queue[: self._MATER_BATCH], queue[self._MATER_BATCH :]
            base = len(self._card_widgets)
            for i, e in enumerate(batch):
                self._card(e, gen, prio=base + i)
        if self._pending.get(gen):
            self._schedule_materialize(gen)
        else:
            self._pending.pop(gen, None)
            self._flush_more_btn(gen)

    def _refresh_hist(self, load_all: bool = False, keep_scroll: bool = False):
        # §44: 滚动锚点 —— 过滤/搜索触发的刷新保持用户当前查看位置
        anchor = self.hc.yview() if keep_scroll else None
        self._thumbs.clear()
        self._more_pending = None  # 上一代挂起的「加载更多」随之作废
        # Fix-5: 每次刷新递增代号，使旧线程的回调自动失效
        self._hist_gen += 1
        cur_gen = self._hist_gen
        self._thumb_loader.set_generation(cur_gen)  # P0-02: 旧任务在解码前即丢弃
        # 清空卡片注册表（将在 _card() 中重新注册）
        self._card_widgets.clear()
        # 重建后 _prev_sel_id 同步到当前 sel_id，避免下次 _update_sidebar_selection
        # 误操作已不存在的旧卡片
        self._prev_sel_id = self.app.sel_id

        for w in self.hi.winfo_children():
            w.destroy()
        self._scroll_widgets.discard(self.hi)
        kw = self.sv.get().strip()
        HIST_PAGE_SIZE = 100
        if not load_all:
            # Fetch one extra row to detect "has more" without loading all rows
            items = get_all_entries(
                keyword=kw, only_favorites=self._fav_only, tag_filter=self._tag_filter, limit=HIST_PAGE_SIZE + 1
            )
            _has_more = len(items) > HIST_PAGE_SIZE
            if _has_more:
                items = items[:HIST_PAGE_SIZE]
        else:
            items = get_all_entries(keyword=kw, only_favorites=self._fav_only, tag_filter=self._tag_filter)
            _has_more = False
        self._update_filter_status()
        if not items:
            self._render_empty_state(kw)
            return
        self._materialize(cur_gen, items)  # P0-02: 页首优先，其余分批
        if _has_more:
            self._queue_more_btn(cur_gen, items[-1]["id"])
        if anchor is not None:
            self.hc.yview_moveto(anchor[0])

    def _render_empty_state(self, kw: str):
        """空态区分四种场景并给出下一步动作（对齐队列/预览空态的指引风格）。"""
        if self._fav_only:
            title, hint, show_clear = _("empty_no_favorites"), _("empty_no_fav_hint"), False
        elif self._tag_filter:
            title, hint, show_clear = _("empty_no_tag_results", tag=self._tag_filter), _("empty_no_match_hint"), False
        elif kw:
            title, hint, show_clear = _("empty_no_match"), _("empty_no_match_hint"), True
        else:
            title, hint, show_clear = _("status_no_records"), _("empty_first_use_hint"), False
        box = tk.Frame(self.hi, bg=C["panel"])
        box.pack(pady=(36, 12), padx=16)
        tk.Label(box, text=title, font=F["body"], bg=C["panel"], fg=C["sub"]).pack()
        tk.Label(
            box,
            text=hint,
            font=F["small"],
            bg=C["panel"],
            fg=C["text_muted"],
            wraplength=260,
            justify="center",
        ).pack(pady=(6, 0))
        if show_clear:
            tk.Button(
                box,
                text=_("btn_clear_search"),
                font=F["small"],
                bd=0,
                bg=C["acc"],
                fg=C["text"],
                padx=10,
                pady=4,
                cursor="hand2",
                command=self._clear_search,
            ).pack(pady=(10, 0))

    # 「加载更多」必须排在整页卡片之后：满页时其余卡片还在分批队列里，
    # 此时直接 pack 会把按钮插在首批 12 张卡片与后续卡片之间，等队列排空再追加
    def _queue_more_btn(self, gen: int, after_id: int) -> None:
        if self._pending.get(gen):
            self._more_pending = (gen, after_id)
        else:
            self._append_more_btn(gen, after_id)

    # 分批队列排空后补排挂起的「加载更多」按钮
    def _flush_more_btn(self, gen: int) -> None:
        pending = self._more_pending
        if not pending or pending[0] != gen:
            return
        self._more_pending = None
        if gen == self._hist_gen:
            self._append_more_btn(gen, pending[1])

    def _append_more_btn(self, gen: int, after_id: int):
        """DATA-003: keyset 分页「加载更多」—— 追加下一页，不全量重载。"""
        self._more_btn = tk.Button(
            self.hi,
            text=_(
                "btn_show_more",
                count=count_entries(
                    keyword=self.sv.get().strip(),
                    only_favorites=self._fav_only,
                    tag_filter=self._tag_filter,
                ),
            ),
            font=F["body"],
            bg=C["acc"],
            fg=C["text"],
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=lambda: self._load_more(gen, after_id),
        )
        self._more_btn.pack(fill="x", padx=8, pady=4)

    def _load_more(self, gen: int, after_id: int):
        """Keyset 分页取下一页并追加卡片（O(limit)，与历史总量无关）。"""
        if gen != self._hist_gen:
            return  # 期间已发生刷新，本次作废
        btn = getattr(self, "_more_btn", None)
        if btn is not None:
            try:
                btn.destroy()
            except tk.TclError:
                pass
            self._more_btn = None
        kw = self.sv.get().strip()
        HIST_PAGE_SIZE = 100
        items = get_entries_keyset(
            after_id=after_id,
            limit=HIST_PAGE_SIZE + 1,
            keyword=kw,
            tag_filter=self._tag_filter,
            only_favorites=self._fav_only,
        )
        has_more = len(items) > HIST_PAGE_SIZE
        if has_more:
            items = items[:HIST_PAGE_SIZE]
        if not items:
            return
        self._materialize(gen, items, prio_offset=len(self._card_widgets))
        if has_more:
            self._queue_more_btn(gen, items[-1]["id"])

    def _card(self, e: dict, gen: int, prio: int = 0):
        """
        渲染单条历史卡片。
        gen: 当前 _hist_gen 值，传给 _load_thumb 以支持过期检测。
        Fix-1: 每个操作图标均绑定 _Tooltip 悬浮说明。
        """
        sel = e["id"] == self.app.sel_id
        is_fav = bool(e.get("favorited", 0))
        cbg = C["card_sel"] if sel else (C["card_fav"] if is_fav else C["panel"])
        border = C["hl"] if sel else (C["star_on"] if is_fav else C["sep"])
        wl = self._card_wraplength(self.app._sidebar_w)

        card = tk.Frame(self.hi, bg=cbg, highlightbackground=border, highlightthickness=1)
        card.pack(fill="x", padx=5, pady=3)
        inn = tk.Frame(card, bg=cbg)
        inn.pack(fill="x", padx=8, pady=8)

        # ── 缩略图（Fix-6: 外套固定像素 Frame + pack_propagate=False）──
        # tk.Label(width=N, height=N) 在无图片时 N 是字符单位（≈630px），
        # 会把 right 挤成 0px 宽，导致标题/信息不可见。
        # 用 Frame 固定像素尺寸，Label 填满 Frame，彻底消除字符单位问题。
        _thumb_f = tk.Frame(inn, bg=cbg, width=THUMB_SIZE, height=THUMB_SIZE)
        _thumb_f.pack(side="left", padx=(0, 10))
        _thumb_f.pack_propagate(False)  # 不让子控件撑大 Frame
        thumb_lbl = tk.Label(_thumb_f, bg=cbg, relief="flat", bd=0)
        thumb_lbl.pack(fill="both", expand=True)
        # Fix-5: 传入 gen 参数
        self._load_thumb(e.get("image_path", ""), thumb_lbl, gen, priority=prio)
        thumb_lbl.bind("<Button-1>", lambda ev, en=e: (self.app._load_entry(en), "break")[1])
        self._bind_scroll(_thumb_f)
        self._bind_scroll(thumb_lbl)

        right = tk.Frame(inn, bg=cbg)
        right.pack(side="left", fill="both", expand=True)

        title = self.app._display_title(e)
        title_lbl = tk.Label(
            right, text=title, font=F["body_b"], bg=cbg, fg=C["text"], wraplength=wl, justify="left", anchor="nw"
        )
        title_lbl.pack(anchor="nw", fill="x")
        title_lbl.bind("<Button-1>", lambda ev, en=e: (self.app._load_entry(en), "break")[1])
        self._bind_scroll(title_lbl)

        ts = e.get("timestamp", "")[:16]
        prov = e.get("provider", "")
        sub_lbl = tk.Label(
            right,
            text=f"{ts}\n{prov}",
            font=F["mono_sm"],
            bg=cbg,
            fg=C["sub"],
            wraplength=wl,
            justify="left",
            anchor="nw",
        )
        sub_lbl.pack(anchor="nw", pady=(2, 0), fill="x")
        sub_lbl.bind("<Button-1>", lambda ev, en=e: (self.app._load_entry(en), "break")[1])
        self._bind_scroll(sub_lbl)

        # 悬停反馈：非选中卡片悬停提亮 + 手型光标，让"整卡可点"可被感知
        hover_targets = [card, inn, right, _thumb_f, thumb_lbl, title_lbl, sub_lbl]

        def _hover_on(_ev=None):
            # 收藏态读实时值：建卡后才收藏的卡片不再参与悬停换色
            if self.app.sel_id == e["id"] or self._card_is_fav(e["id"], is_fav):
                return
            for w in hover_targets:
                try:
                    w.config(bg=C["card"])
                except tk.TclError:
                    pass

        def _hover_off(_ev=None):
            if self.app.sel_id == e["id"] or self._card_is_fav(e["id"], is_fav):
                return
            for w in hover_targets:
                try:
                    w.config(bg=cbg)
                except tk.TclError:
                    pass

        for _hw in hover_targets:
            _hw.bind("<Enter>", _hover_on, add="+")
            _hw.bind("<Leave>", _hover_off, add="+")
            try:
                _hw.config(cursor="hand2")
            except tk.TclError:
                pass

        # ── 标签芯片 ─────────────────────────────────────────
        tags_str = e.get("tags", "") or ""
        tags_list = [t.strip() for t in tags_str.split(",") if t.strip()]
        if tags_list:
            tf = tk.Frame(right, bg=cbg)
            tf.pack(anchor="nw", pady=(3, 0), fill="x")
            for tag in tags_list[:4]:
                tc = tag_color(tag)
                tl = tk.Label(tf, text=tag, font=F["tiny_b"], bg=tc, fg="white", padx=5, pady=1)
                tl.pack(side="left", padx=(0, 3))
                tl.bind("<Button-1>", lambda ev, t=tag: self._set_tag_filter(t))
                self._bind_scroll(tl)
            self._bind_scroll(tf)

        # ── 操作按钮行（Fix-1: 每个按钮绑定 _Tooltip）─────────
        btn_row = tk.Frame(right, bg=cbg)
        btn_row.pack(anchor="nw", pady=(6, 0))
        self._bind_scroll(btn_row)

        # ✏ 重命名
        edit_btn = tk.Button(
            btn_row,
            text=glyph("edit"),
            font=icon_font(11),
            bg=cbg,
            fg=C["sub"],
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["acc"],
            command=lambda en=e, r=right, t=title_lbl: self._rename_inline(en, card, r, t),
        )
        edit_btn.pack(side="left", padx=(0, 2))
        _Tooltip(edit_btn, _("btn_rename"))

        # ★ 收藏
        star_fg = C["star_on"] if is_fav else C["text_muted"]
        star_txt = glyph("star_fill") if is_fav else glyph("star_outline")
        star_tip = _("tip_remove_from_favorites") if is_fav else _("tip_add_to_favorites")
        star_btn = tk.Button(
            btn_row,
            text=star_txt,
            font=icon_font(12),
            bg=cbg,
            fg=star_fg,
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["acc"],
            command=lambda en=e: self._toggle_fav(en),
        )
        star_btn.pack(side="left", padx=(0, 2))
        _Tooltip(star_btn, star_tip)

        # 🏷 标签
        tag_btn = tk.Button(
            btn_row,
            text=glyph("tag"),
            font=icon_font(11),
            bg=cbg,
            fg=C["sub"],
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["acc"],
            command=lambda en=e: self._open_tag_editor(en),
        )
        tag_btn.pack(side="left", padx=(0, 2))
        _Tooltip(tag_btn, _("btn_tag"))

        # ⚖ 对比
        cmp_btn = tk.Button(
            btn_row,
            text=glyph("compare"),
            font=icon_font(11),
            bg=cbg,
            fg=C["purple_soft"],
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["purple_deep"],
            command=lambda en=e: self.app._set_cmp_from_entry(en),
        )
        cmp_btn.pack(side="left", padx=(0, 2))
        _Tooltip(cmp_btn, _("tip_set_as_right_compare"))

        # 📚 保存为词条：一键把提示词收进词库「我的词条」分类
        phrase_btn = tk.Button(
            btn_row,
            text=glyph("save"),
            font=icon_font(11),
            bg=cbg,
            fg=C["sub"],
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["acc"],
            command=lambda en=e: self._save_prompt_as_phrase(en),
        )
        phrase_btn.pack(side="left", padx=(0, 2))
        _Tooltip(phrase_btn, _("btn_save_as_phrase"))

        # 🗑 删除
        del_btn = tk.Button(
            btn_row,
            text=glyph("trash"),
            font=icon_font(11),
            bg=cbg,
            fg=C["neg_fg"],
            bd=0,
            padx=4,
            cursor="hand2",
            activebackground=C["hl"],
            command=lambda en=e: self._del_entry(en["id"]),
        )
        del_btn.pack(side="left")
        _Tooltip(del_btn, _("btn_delete"))

        for w in [card, inn, right]:
            # "break" 阻止事件向父控件冒泡，确保 _load_entry 每次点击只调用一次
            w.bind("<Button-1>", lambda ev, en=e: (self.app._load_entry(en), "break")[1])
            self._bind_scroll(w)

        # ── 右键菜单（快速操作，减少操作层级）────────────────
        def _show_ctx(ev, en=e):
            """弹出右键上下文菜单（使用共享单例，避免每次右键创建新 Menu widget）"""
            if self._ctx_menu is None:
                self._ctx_menu = tk.Menu(
                    self.app.root,
                    tearoff=0,
                    bg=C["panel"],
                    fg=C["text"],
                    activebackground=C["acc"],
                    activeforeground="white",
                    font=F["body"],
                )
            menu = self._ctx_menu
            menu.delete(0, "end")

            # 📋 复制提示词
            def _copy_prompt():
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(en["prompt"])
                self.app._st(_("status_copied_prompt"), "ok")

            # 📁 复制图片路径
            def _copy_path():
                p = en.get("image_path", "")
                if p:
                    self.app.root.clipboard_clear()
                    self.app.root.clipboard_append(p)
                    self.app._toast(_("path_copied"), "success")

            # 🔁 一键重新生成（填入输入框并立即生成）
            def _regen():
                self.app.pt.delete("1.0", "end")
                self.app.pt.insert("1.0", en["prompt"])
                self.app._gen()

            # 🔍 在查看器中打开
            def _open_viewer_ctx():
                p = en.get("image_path", "")
                if p and os.path.exists(p):
                    self.app.cur_path = p
                    with open(p, "rb") as _fh:
                        self.app._cur_bytes = _fh.read()
                    self.app._open_viewer()

            # ➕ 加入生成队列
            def _add_to_queue():
                sz = self.app.szv.get()
                psel = self.app.pv.get()
                pord = None if psel == _("provider_auto") else [provider_id_for(psel)]
                self.app._queue_panel.add_task(en["prompt"], sz, pord)
                self.app._switch_to_queue_tab()
                self.app._toast(_("toast_added_to_queue"), "success")

            # 📂 在文件夹中显示（§62：资源管理器定位并选中文件）
            def _show_in_folder():
                p = en.get("image_path", "")
                if p and os.path.exists(p):
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])

            # §61：高频动作在上，危险操作永远最后
            menu.add_command(label=_("ctx_open_in_viewer"), command=_open_viewer_ctx)
            menu.add_command(label=_("ctx_regen"), command=_regen)
            menu.add_separator()
            menu.add_command(label=_("ctx_copy_prompt"), command=_copy_prompt)
            menu.add_command(label=_("ctx_copy_path"), command=_copy_path)
            menu.add_command(label=_("ctx_show_in_folder"), command=_show_in_folder)
            menu.add_command(label=_("ctx_add_to_queue"), command=_add_to_queue)
            menu.add_separator()
            menu.add_command(
                label=_("ctx_delete_entry"), command=lambda en_=en: self._del_entry(en_["id"]), foreground=C["neg_fg"]
            )
            menu.post(ev.x_root, ev.y_root)

        for w in [card, inn, right, _thumb_f, thumb_lbl, title_lbl, sub_lbl]:
            w.bind("<Button-3>", _show_ctx)

        # ── 卡片颜色注册表（轻量选中态切换，无需重建列表）──────
        # 收集所有使用 cbg 的控件（用于选中/取消选中时更新背景色）
        _cbg_widgets = [
            inn,
            right,
            title_lbl,
            sub_lbl,
            btn_row,
            edit_btn,
            star_btn,
            tag_btn,
            cmp_btn,
            phrase_btn,
            del_btn,
            _thumb_f,
            thumb_lbl,
        ]
        if tags_list:
            # tf 是 right 的子 Frame，bg 也是 cbg
            for _w in right.winfo_children():
                if isinstance(_w, tk.Frame) and _w not in _cbg_widgets:
                    _cbg_widgets.append(_w)

        def _sel_updater(is_selected, _is_fav, _card=card, _cbg_w=list(_cbg_widgets)):
            new_cbg = C["card_sel"] if is_selected else (C["card_fav"] if _is_fav else C["panel"])
            new_border = C["hl"] if is_selected else (C["star_on"] if _is_fav else C["sep"])
            try:
                # card 自身的底色是内层四周 8px 的边圈，必须一起换，
                # 否则原地选中的卡片外圈仍是旧色
                _card.config(bg=new_cbg, highlightbackground=new_border)
                for w in _cbg_w:
                    try:
                        w.config(bg=new_cbg)
                    except Exception:
                        pass
            except Exception:
                pass

        # 存储 card 和 star_btn 引用，支持原地更新（避免单条操作触发全量重建）
        self._card_widgets[e["id"]] = {
            "fn": _sel_updater,
            "is_fav": is_fav,
            "card": card,
            "star_btn": star_btn,
        }

    # ══════════════════════════════════════════════════════════
    #   轻量选中态切换（不重建列表，零闪烁）
    # ══════════════════════════════════════════════════════════
    def _update_sidebar_selection(self, new_id: int):
        """
        仅修改前一张和新一张卡片的背景色/边框色，
        完全不销毁/重建任何 widget，彻底消除与 viewer 的竞态。
        """
        old_id = getattr(self, "_prev_sel_id", None)
        # 取消旧选中态
        if old_id is not None and old_id != new_id:
            cd = self._card_widgets.get(old_id)
            if cd:
                try:
                    cd["fn"](False, cd["is_fav"])
                except Exception:
                    pass
        # 设置新选中态
        cd = self._card_widgets.get(new_id)
        if cd:
            try:
                cd["fn"](True, cd["is_fav"])
            except Exception:
                pass
        self._prev_sel_id = new_id

    # ══════════════════════════════════════════════════════════
    #   键盘导航（§58）：在可见（过滤后）列表上移动并滚动入视
    # ══════════════════════════════════════════════════════════
    def visible_ids(self) -> list:
        """当前可见卡片的 id，按显示顺序（键集分页追加顺序即显示顺序）。"""
        return list(self._card_widgets.keys())

    def navigate_selection(self, step: int = 0, jump: str | None = None):
        """移动键盘选中项；返回目标 entry id，空列表返回 None。

        以选中高亮充当键盘焦点指示（卡片为不可获焦 Frame 的既有结构），
        选中变化后由 App._load_entry 统一刷新工作区与查看器。
        """
        ids = self.visible_ids()
        if not ids:
            return None
        if jump == "home":
            idx = 0
        elif jump == "end":
            idx = len(ids) - 1
        else:
            try:
                idx = ids.index(self.app.sel_id)
            except ValueError:
                idx = 0 if step > 0 else len(ids) - 1
            else:
                idx = max(0, min(len(ids) - 1, idx + step))
        target = ids[idx]
        card = self._card_widgets.get(target, {}).get("card")
        if card is not None:
            self._reveal_card(card)
        return target

    def _reveal_card(self, card):
        """仅当卡片越出视口时平移画布，不打断用户当前浏览位置。"""
        self.hc.update_idletasks()
        content_h = self.hi.winfo_reqheight() or 1
        y = card.winfo_y()
        h = max(1, card.winfo_height())
        view_h = max(1, self.hc.winfo_height())
        view_top = self.hc.yview()[0] * content_h
        if y < view_top:
            self.hc.yview_moveto(max(0.0, y / content_h))
        elif y + h > view_top + view_h:
            self.hc.yview_moveto(min(1.0, max(0.0, (y + h - view_h) / content_h)))

    # ══════════════════════════════════════════════════════════
    #   彻底修复：缩略图异步加载（双重校验防 widget ID 复用污染）
    # ══════════════════════════════════════════════════════════
    def _load_thumb(self, path: str, label: tk.Label, gen: int, priority: int = 0):
        """
        安全异步加载缩略图（P0-02/03：优先级队列 + L2 解码缓存）。

        守卫机制不变：
          1. gen 代号：loader 在解码前丢弃过期任务；_apply 回调再次校验
          2. widget token：label 上的唯一 token 防止 widget ID 复用污染
        解码/合成在工作线程（ThumbnailLoader），UI 操作严格经 after(0) 回主线程。
        """
        import uuid as _uuid

        token = _uuid.uuid4().hex
        label._thumb_token = token  # type: ignore[attr-defined]

        def _apply(ci, tok=token, lbl=label, g=gen):
            # 双重校验：gen 代号 + widget token
            if self._hist_gen != g:
                return
            try:
                if not lbl.winfo_exists():
                    return
                if getattr(lbl, "_thumb_token", None) != tok:
                    return
                ph = ImageTk.PhotoImage(ci)
                self._thumbs[path] = ph
                lbl.config(image=ph, text="", width=THUMB_SIZE, height=THUMB_SIZE)
            except tk.TclError:
                pass

        def _apply_missing(tok=token, lbl=label, g=gen):
            if self._hist_gen != g:
                return
            try:
                if not lbl.winfo_exists():
                    return
                if getattr(lbl, "_thumb_token", None) != tok:
                    return
                lbl.config(text=glyph("image"), font=icon_font(24), width=6, height=3)
            except tk.TclError:
                pass

        self._thumb_loader.submit(path, THUMB_SIZE, priority, gen, on_ready=_apply, on_missing=_apply_missing)

    # ══════════════════════════════════════════════════════════
    #   标签编辑器
    # ══════════════════════════════════════════════════════════
    def _open_tag_editor(self, entry: dict):
        title_str = self.app._display_title(entry)
        cur_tags = [t.strip() for t in (entry.get("tags") or "").split(",") if t.strip()]
        all_db_tags = [t for t in get_all_tags() if t not in cur_tags]

        win = tk.Toplevel(self.app.root)
        win.title(_("dlg_edit_tag_title", name=title_str[:30]))
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(self.app.root)  # 归属主窗：模态期间点击外部不会关闭/推后
        win.grab_set()
        win.update_idletasks()
        # 窗口几何按缩放系数放大（高 DPI 下字体放大）
        tw, th = scaled(win, 440), scaled(win, 460)
        x = self.app.root.winfo_x() + (self.app.root.winfo_width() - tw) // 2
        y = self.app.root.winfo_y() + (self.app.root.winfo_height() - th) // 2
        win.geometry(f"{tw}x{th}+{max(0, x)}+{max(0, y)}")

        hdr = tk.Frame(win, bg=C["acc"])
        hdr.pack(fill="x")
        tk.Label(hdr, text=_("lbl_edit_tag"), font=F["h2"], bg=C["acc"], fg="white").pack(side="left", padx=14, pady=8)
        tk.Label(
            hdr, text=_("dlg_edit_tag_entry", name=title_str[:24]), font=F["body"], bg=C["acc"], fg=C["chip_info_fg"]
        ).pack(side="right", padx=14)

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=14, pady=10)
        tk.Label(body, text=_("lbl_current_tags"), font=F["body_b"], bg=C["bg"], fg=C["sub"]).pack(anchor="w")
        cur_f = tk.Frame(body, bg=C["bg"], height=36)
        cur_f.pack(fill="x", pady=(4, 8))
        live_tags = list(cur_tags)

        def _rebuild_cur():
            for w in cur_f.winfo_children():
                w.destroy()
            if not live_tags:
                tk.Label(cur_f, text=_("status_no_records"), font=F["small_i"], bg=C["bg"], fg=C["sub"]).pack(
                    side="left"
                )
                return
            for tag in live_tags:
                tc = tag_color(tag)
                fr = tk.Frame(cur_f, bg=tc)
                fr.pack(side="left", padx=(0, 4))
                tk.Label(fr, text=tag, font=F["small_b"], bg=tc, fg="white", padx=5, pady=2).pack(side="left")
                rm_tag_btn = tk.Button(
                    fr,
                    text=glyph("close"),
                    font=icon_font(8),
                    bg=tc,
                    fg="white",
                    bd=0,
                    padx=2,
                    pady=1,
                    cursor="hand2",
                    command=lambda t=tag: _remove(t),
                )
                rm_tag_btn.pack(side="left")
                attach_tooltip(rm_tag_btn, "tip_remove_tag")

        def _remove(tag):
            if tag in live_tags:
                live_tags.remove(tag)
            _rebuild_cur()

        def _add(tag):
            if tag and tag not in live_tags:
                live_tags.append(tag)
            _rebuild_cur()

        _rebuild_cur()

        tk.Frame(body, bg=C["sep"], height=1).pack(fill="x", pady=(0, 6))
        tk.Label(body, text=_("lbl_select_from_history"), font=F["body_b"], bg=C["bg"], fg=C["sub"]).pack(anchor="w")
        sug_f = tk.Frame(body, bg=C["bg"])
        sug_f.pack(fill="x", pady=(4, 8))
        if all_db_tags:
            for tag in all_db_tags[:16]:
                tk.Button(
                    sug_f,
                    text=tag,
                    font=F["small"],
                    bg=C["acc"],
                    fg="white",
                    bd=0,
                    padx=7,
                    pady=2,
                    cursor="hand2",
                    command=lambda t=tag: _add(t),
                ).pack(side="left", padx=(0, 4), pady=2)
        else:
            tk.Label(sug_f, text=_("lbl_no_history_tags"), font=F["small_i"], bg=C["bg"], fg=C["sub"]).pack(side="left")

        tk.Frame(body, bg=C["sep"], height=1).pack(fill="x", pady=(0, 6))
        tk.Label(body, text=_("lbl_new_tag"), font=F["body_b"], bg=C["bg"], fg=C["sub"]).pack(anchor="w")
        nr = tk.Frame(body, bg=C["bg"])
        nr.pack(fill="x", pady=(4, 0))
        nv = tk.StringVar()
        nef = tk.Frame(nr, bg=C["entry"])
        nef.pack(side="left", fill="x", expand=True)
        ne = tk.Entry(
            nef,
            textvariable=nv,
            bg=C["entry"],
            fg=C["text"],
            insertbackground="white",
            font=F["body"],
            bd=0,
            relief="flat",
        )
        ne.pack(fill="x", padx=8, ipady=5)

        def _confirm_new(ev=None):
            val = nv.get().strip()
            if val:
                _add(val)
                nv.set("")

        tk.Button(
            nr,
            text=_("btn_confirm"),
            font=F["body"],
            bg=C["ok"],
            fg=C["ok_fg"],
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            command=_confirm_new,
        ).pack(side="left", padx=(6, 0))
        ne.bind("<Return>", _confirm_new)

        bot = tk.Frame(win, bg=C["panel"])
        bot.pack(fill="x", side="bottom")

        def _save():
            update_tags(entry["id"], ",".join(live_tags))
            self.app._refresh_hist(keep_scroll=True)
            self._refresh_tag_chips()
            self.app._refresh_tag_stats()
            self.app._log(f"🏷 更新标签 id={entry['id']} → {','.join(live_tags)}")
            win.destroy()

        tk.Button(
            bot,
            text="✅  " + _("btn_save").strip(),
            font=F["btn"],
            bg=C["ok"],
            fg=C["ok_fg"],
            bd=0,
            padx=22,
            pady=8,
            cursor="hand2",
            command=_save,
        ).pack(side="right", padx=14, pady=10)
        tk.Button(
            bot,
            text=_("btn_cancel"),
            font=F["body"],
            bg=C["panel"],
            fg=C["sub"],
            bd=0,
            padx=14,
            pady=8,
            cursor="hand2",
            command=win.destroy,
        ).pack(side="right", pady=10)

    # ══════════════════════════════════════════════════════════
    #   重命名 / 收藏 / 删除
    # ══════════════════════════════════════════════════════════
    def _rename_inline(self, entry, card, right, title_lbl):
        if self._inline_frame is not None:
            try:
                self._inline_frame.destroy()
            except Exception:
                pass
            self._inline_frame = None
        cbg = card.cget("bg")
        inline = tk.Frame(right, bg=cbg)
        inline.pack(anchor="nw", fill="x", pady=(4, 0))
        self._inline_frame = inline
        nick_var = tk.StringVar(value=entry.get("nickname") or "")
        ent = tk.Entry(
            inline,
            textvariable=nick_var,
            width=18,
            bg=C["entry"],
            fg=C["text"],
            insertbackground="white",
            font=F["body"],
            bd=1,
            relief="solid",
            highlightbackground=C["acc"],
            highlightthickness=1,
        )
        ent.pack(fill="x", ipady=4)
        ent.focus_set()
        ent.icursor("end")
        tip = tk.Label(
            inline, text=_("lbl_char_count", cur=0, max=self.app.MAX_NICK_LEN), font=F["tiny"], bg=cbg, fg=C["sub"]
        )
        tip.pack(anchor="e")

        def _on_key(*_args):
            v = nick_var.get()
            if len(v) > self.app.MAX_NICK_LEN:
                nick_var.set(v[: self.app.MAX_NICK_LEN])
            tip.config(text=_("lbl_char_count", cur=len(nick_var.get()), max=self.app.MAX_NICK_LEN))

        nick_var.trace("w", _on_key)
        _on_key()
        btn2 = tk.Frame(inline, bg=cbg)
        btn2.pack(fill="x", pady=(3, 0))

        def _confirm():
            # 内联重命名本身已是显式编辑且可再次修改，回车即提交，
            # 不再叠加模态确认（避免训练用户无脑回车穿过确认框）
            nn = nick_var.get().strip()
            rename_entry(entry["id"], nn)
            try:
                inline.destroy()
                self._inline_frame = None
            except Exception:
                pass
            disp = (
                nn
                if nn
                else (
                    entry["prompt"][: self.app.MAX_NICK_LEN]
                    + ("…" if len(entry["prompt"]) > self.app.MAX_NICK_LEN else "")
                )
            )
            title_lbl.config(text=disp)

        def _cancel():
            try:
                inline.destroy()
                self._inline_frame = None
            except Exception:
                pass

        tk.Button(
            btn2,
            text=_("btn_confirm"),
            font=F["small"],
            bg=C["ok"],
            fg=C["ok_fg"],
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=_confirm,
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            btn2,
            text=_("btn_cancel"),
            font=F["small"],
            bg=C["panel"],
            fg=C["sub"],
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
            command=_cancel,
        ).pack(side="left")
        ent.bind("<Return>", lambda ev: _confirm())
        ent.bind("<Escape>", lambda ev: _cancel())

    # 卡片当前的收藏态：原地切换后以注册表为准，卡片已销毁则退回建卡时的值
    def _card_is_fav(self, entry_id: int, fallback: bool = False) -> bool:
        cd = self._card_widgets.get(entry_id)
        return bool(cd["is_fav"]) if cd else fallback

    def _toggle_fav(self, entry):
        # 高频整理动作：即点即切换 + toast 反馈，不再弹两次模态框
        # entry 是建卡时捕获的快照：状态以卡片注册表为准并回写，
        # 否则同一张卡片第二次点击仍读到旧值，星标只加得上去、点不掉
        cd = self._card_widgets.get(entry["id"])
        if cd is not None:
            entry["favorited"] = 1 if cd["is_fav"] else 0
        new_fav = not bool(entry.get("favorited", 0))
        try:
            toggle_favorite(entry["id"], new_fav)
        except Exception as exc:
            self.app._log(f"⚠ 切换收藏失败 id={entry['id']}: {exc}")
            self.app._toast(_("toast_fav_failed"), "error")
            return
        entry["favorited"] = 1 if new_fav else 0
        title = self.app._display_title(entry)
        self.app._toast(_("toast_fav_on" if new_fav else "toast_fav_off", name=title), "info")

        cd = self._card_widgets.get(entry["id"])
        if cd and not self._fav_only:
            # 原地更新：仅改星号颜色 + 卡片背景，不重建列表
            cd["is_fav"] = new_fav
            try:
                cd["star_btn"].config(
                    text=glyph("star_fill") if new_fav else glyph("star_outline"),
                    fg=C["star_on"] if new_fav else C["text_muted"],
                )
                cd["fn"](entry["id"] == self.app.sel_id, new_fav)
            except Exception:
                self.app._refresh_hist()  # 退化：widget 已销毁则全量刷新
        else:
            # 仅收藏模式下需重建（卡片可能需要从列表消失）
            self.app._refresh_hist()

    def _save_prompt_as_phrase(self, entry: dict):
        """把该记录的提示词一键保存为词库词条（存入「我的词条」分类）。"""
        text = (entry.get("prompt") or "").strip()
        if not text:
            self.app._toast(_("phrase_save_empty"), "warning")
            return
        try:
            added = add_custom_phrase(MY_PHRASES_CATEGORY, text)
        except Exception as exc:
            self.app._toast(_("phrase_save_failed", err=str(exc)[:120]), "error")
            return
        if added:
            self.app._toast(_("phrase_save_done"), "success")
        else:
            self.app._toast(_("phrase_save_dup"), "info")
        # 词库面板开着的话同步刷新，让新词条立即可见
        panel = getattr(self.app, "_phrase_panel", None)
        if panel is not None:
            try:
                if panel.winfo_exists():
                    panel.refresh()
            except Exception:
                pass

    def _del_entry(self, eid):
        if not messagebox.askyesno(_("dlg_tip"), _("dlg_confirm_delete"), parent=self.app.root, default=messagebox.NO):
            return
        try:
            delete_entry(eid, remove_file=True)
        except Exception as exc:
            # 数据库锁/磁盘错误不能让删除看起来成功：UI 保持原状并明确报错
            messagebox.showerror(_("dlg_tip"), _("dlg_delete_failed", err=str(exc)[:200]), parent=self.app.root)
            return

        # 原地移除卡片，不重建整个列表
        cd = self._card_widgets.pop(eid, None)
        if cd and cd.get("card"):
            try:
                cd["card"].destroy()
                if self.app.sel_id == eid:
                    # 仅清理预览/对比/选中态：保留提示词草稿、筛选与滚动
                    self.app.sel_id = None
                    self.app._clear_preview_selection()
                self._refresh_tag_chips()
                return
            except Exception:
                pass  # 退化到全量刷新

        # 退化路径：卡片 widget 已不存在
        if self.app.sel_id == eid:
            self.app.sel_id = None
            self.app._clear_preview_selection()
            self.app._refresh_hist()
        else:
            self.app._refresh_hist()

    def _clear_hist(self):
        n = count_entries()
        if not n:
            return
        if messagebox.askyesno(
            _("dlg_confirm_clear"),
            _("dlg_confirm_clear_n_body", n=n),
            parent=self.app.root,
            icon="warning",
            default=messagebox.NO,
        ):
            try:
                clear_all_entries()
            except Exception as exc:
                messagebox.showerror(_("dlg_tip"), _("dlg_delete_failed", err=str(exc)[:200]), parent=self.app.root)
                return
            # 全部记录已清除，选中项与预览不得再指向已不存在的图
            self.app.sel_id = None
            self.app._clear_preview_selection()
            self._refresh_hist()
