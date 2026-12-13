"""
ui/batch_panel.py  v2
─────────────────────
Fix-3: ≥4张时底部按钮栏消失
  · _Cell 内部改用 grid 布局（canvas row=0 weight=1，bot row=1 weight=0）
  · 无论父框架高度多小，bot 始终固定在行1，不会被挤压消失

Fix-4: 查看对比后点「返回」清空面板 / 无法再次生成变体
  · ctrl 和 grid_host 存为 self._ctrl / self._grid_host
  · _show_compare : pack_forget ctrl+grid_host，pack cmp_frame
  · _hide_compare : pack_forget cmp_frame，重新 pack ctrl+grid_host
  · reset() 先调用 _hide_compare() 确保面板恢复正常布局
"""

import io
import inspect
import os
import threading
import tkinter as tk
from PIL import Image, ImageTk
from config.fonts import F
from config.ui_geometry import scaled
from config.theme import DARK_THEME as C
from config.i18n import _
from services.generation.errors import GenerationCancelled
from ui.button_states import set_enabled
from ui.canvas_image import draw_image
from ui.error_text import short_error_text


CELL_W = 260
CELL_H = 200
BOT_H = 38  # 底部按钮栏高度
MAX_CELLS = 6
COLS = 3
ROWS = 2


def _same_file(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _remove_variant_file(path: str) -> bool:
    # 清理未被保留的变体文件。走 safe_delete_file()：路径必须落在受管图片
    # 目录内才删除，不能绕过路径穿越/符号链接防护；越界或已被移除时静默。
    #
    # 只进回收站：变体文件不在历史里，用户从没有逐张确认过要删它。回收站
    # 收不了（该盘禁用了回收站、超出容量上限、用户在「永久删除」确认框里
    # 选了否）时文件留在原处，返回 False，由调用方在日志里给出位置。
    from data.file_ownership import safe_delete_file

    try:
        return safe_delete_file(path, allow_permanent=False)
    except (ValueError, OSError):
        return False


class _Cell:
    """网格中的单个图片格（v2：内部用 grid 布局保证按钮栏始终可见）。"""

    def __init__(self, master: tk.Frame, idx: int, batch_panel):
        self.idx = idx
        self.bp = batch_panel
        self.data = None
        self.path = None
        self.used = ""
        self.img_obj = None
        self._photo = None
        self.state = "empty"  # empty | loading | done | kept | discarded
        self.cmp_role = None  # None | "A" | "B"

        # 外框（放入 grid_host 的 grid 布局）
        self.frame = tk.Frame(master, bg=C["empty"], highlightbackground=C["sep"], highlightthickness=1)
        row, col = divmod(idx, COLS)
        self.frame.grid(row=row, column=col, padx=3, pady=3, sticky="nsew")

        # ── 内部用 grid：row0 = canvas（弹性），row1 = bot（固定 BOT_H）──
        self.frame.rowconfigure(0, weight=1)
        self.frame.rowconfigure(1, weight=0, minsize=BOT_H)
        self.frame.columnconfigure(0, weight=1)

        # 图片 Canvas
        self.canvas = tk.Canvas(self.frame, bg=C["empty"], width=CELL_W, height=CELL_H, bd=0, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self._thumb_pending = False  # 结果早于布局到达：按默认尺寸先画，布局后再重画
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        # 占位文字（空态说明，需满足正文 4.5:1）
        self._ph_id = self.canvas.create_text(
            CELL_W // 2, CELL_H // 2 - 10, text=f"— {idx + 1} —", font=F["body"], fill=C["text_muted"], anchor="center"
        )

        # 底部操作栏（固定高度，永远在 row=1）
        self.bot = tk.Frame(self.frame, bg=C["inset"], height=scaled(self, BOT_H))
        self.bot.grid(row=1, column=0, sticky="ew")
        self.bot.grid_propagate(False)  # 防止子控件撑开

        self.keep_btn = tk.Button(
            self.bot,
            text=_("btn_keep"),
            font=F["small_b"],
            bg=C["keep_bg"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            state="disabled",
            command=self._keep,
        )
        self.keep_btn.pack(side="left", padx=(4, 2), pady=4)

        self.dis_btn = tk.Button(
            self.bot,
            text=_("btn_discard"),
            font=F["small"],
            bg=C["dis_bg"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            state="disabled",
            command=self._discard,
        )
        self.dis_btn.pack(side="left", padx=(0, 2), pady=4)

        self.cmp_btn = tk.Button(
            self.bot,
            text=_("btn_compare"),
            font=F["small"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            state="disabled",
            command=self._toggle_compare,
        )
        self.cmp_btn.pack(side="left", pady=4)

        self.status_lbl = tk.Label(
            self.bot, text=_("batch_status_waiting"), font=F["mono_tiny"], bg=C["inset"], fg=C["sub"]
        )
        self.status_lbl.pack(side="right", padx=6)

    # ── 状态更新 ────────────────────────────────────────────────
    def set_loading(self):
        self.state = "loading"
        self.canvas.itemconfig(self._ph_id, text=_("batch_loading"), fill=C["warn"])
        self.frame.config(highlightbackground=C["warn"])
        self.status_lbl.config(text=_("batch_status_generating"))

    def set_done(self, data: bytes, path: str, used: str):
        self.state = "done"
        self.data = data
        self.path = path
        self.used = used
        self.img_obj = Image.open(io.BytesIO(data))
        try:
            self._render_thumb()
        except Exception as exc:
            # 缩略图渲染失败不能中断状态更新：否则按钮不启用、批次计数
            # 不前进，整个面板会永远停在「生成中」并挡住单图生成
            self.bp.app._log(f"⚠ 变体缩略图渲染失败 #{self.idx + 1}: {exc}")
        set_enabled(self.keep_btn, True)
        set_enabled(self.dis_btn, True)
        set_enabled(self.cmp_btn, True)
        self.frame.config(highlightbackground=C["ok"])
        self.status_lbl.config(text=used[:20])

    def set_error(self, msg: str):
        self.state = "error"
        self.canvas.itemconfig(self._ph_id, text=_("batch_error"), fill=C["hl"])
        self.frame.config(highlightbackground=C["hl"])
        self.status_lbl.config(text=msg[:22])
        set_enabled(self.dis_btn, True)  # 允许手动丢弃

    def _render_thumb(self):
        self.canvas.update_idletasks()
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        # 画布还没完成布局（变体页不是当前页 / 窗口尚未显示）时宽高只有 1：
        # 拿它算缩略图会得到非正数。先按默认尺寸画，布局就绪后重画一次。
        if cw < 32 or ch < 32:
            cw, ch = CELL_W, CELL_H
            self._thumb_pending = True
        else:
            self._thumb_pending = False
        img = self.img_obj.copy()
        img.thumbnail((cw - 4, ch - 4), Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        draw_image(self.canvas, cw // 2, ch // 2, self._photo, C["empty"], tags=("img",))
        self.canvas.bind("<Double-Button-1>", lambda e: self.bp._open_cell_viewer(self))

    def _on_canvas_configure(self, _event=None):
        if self._thumb_pending and self.img_obj is not None:
            self._render_thumb()

    # ── 操作 ────────────────────────────────────────────────────
    def _keep(self):
        if self.state != "done":
            return
        if not self.bp._keep_cell(self):
            # 保留失败（重存图片/写库异常）：必须停在「完成」态，让用户能
            # 重试或丢弃。此前无条件标成「已保留」并禁用按钮，历史上没有
            # 这条记录、图片也找不回来，是一次假成功。
            set_enabled(self.keep_btn, True, text=_("btn_keep"), bg=C["keep_bg"])
            return
        self.state = "kept"
        set_enabled(self.keep_btn, False, text=_("batch_cell_kept"), bg=C["ok"])
        set_enabled(self.dis_btn, False)
        self.frame.config(highlightbackground=C["ok"])

    def _discard(self):
        if self.state not in ("done", "error"):
            return
        self.bp._discard_cell(self)
        self.state = "discarded"
        self.canvas.delete("all")
        self.canvas.create_text(
            CELL_W // 2,
            CELL_H // 2,
            text=_("batch_cell_discarded"),
            font=F["input"],
            fill=C["text_muted"],
        )
        set_enabled(self.keep_btn, False)
        set_enabled(self.dis_btn, False)
        set_enabled(self.cmp_btn, False)
        self.frame.config(highlightbackground=C["sep"])

    def _toggle_compare(self):
        self.bp._toggle_cmp_cell(self)

    def mark_cmp(self, role):
        self.cmp_role = role
        if role == "A":
            self.frame.config(highlightbackground=C["cmp_a"], highlightthickness=2)
            self.cmp_btn.config(text="A ×", bg=C["cmp_a"])
        elif role == "B":
            self.frame.config(highlightbackground=C["cmp_b"], highlightthickness=2)
            self.cmp_btn.config(text="B ×", bg=C["cmp_b"])
        else:
            self.frame.config(highlightbackground=C["ok"], highlightthickness=1)
            self.cmp_btn.config(text=_("btn_compare"), bg=C["acc"])

    def reset(self):
        self.data = self.path = self.img_obj = self._photo = None
        self.used = ""
        self.state = "empty"
        self.cmp_role = None
        self._thumb_pending = False
        self.canvas.delete("all")
        self._ph_id = self.canvas.create_text(
            CELL_W // 2,
            CELL_H // 2 - 10,
            text=f"— {self.idx + 1} —",
            font=F["label_lg"],
            fill=C["text_muted"],
            anchor="center",
        )
        set_enabled(self.keep_btn, False, text=_("btn_keep"), bg=C["keep_bg"])
        set_enabled(self.dis_btn, False)
        set_enabled(self.cmp_btn, False, text=_("btn_compare"), bg=C["acc"])
        self.status_lbl.config(text=_("batch_status_waiting"))
        self.frame.config(highlightbackground=C["sep"], highlightthickness=1)
        try:
            self.canvas.unbind("<Double-Button-1>")
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════
class BatchPanel(tk.Frame):
    """批量变体面板主控件 v2。"""

    def __init__(self, master, parent_app):
        super().__init__(master, bg=C["bg"])
        self.app = parent_app
        self._cells = []
        self._n = 0
        self._done_cnt = 0
        self._running = False  # 防止并发 start_batch
        self._batch_gen = 0  # 版本号：旧批次 stale after() 回调通过对比自动失效
        self._batch_token = None  # 当前批次的 CancellationToken（JOB-001）
        self._params = None  # 当前批次参数快照（start_batch 写入）
        self._cmp_a = None
        self._cmp_b = None
        self._cmp_mode = False
        self._on_keep = None
        self._viewed_variant_paths: set[str] = set()  # 因正在预览而暂缓清理的变体文件

        # 这两个引用在 _build 中赋值，用于 show/hide compare 切换
        self._ctrl = None
        self._grid_host = None

        self._build()

    # ── UI 构建 ──────────────────────────────────────────────
    def _build(self):
        # ── 顶部控制栏（存引用 self._ctrl）────────────────────
        self._ctrl = tk.Frame(self, bg=C["inset"], height=scaled(self, 44))
        self._ctrl.pack(fill="x")
        self._ctrl.pack_propagate(False)

        tk.Label(self._ctrl, text=_("batch_panel_title"), font=F["small_b"], bg=C["inset"], fg=C["text"]).pack(
            side="left", padx=10, pady=6
        )

        self._progress_lbl = tk.Label(self._ctrl, text="", font=F["body"], bg=C["inset"], fg=C["warn"])
        self._progress_lbl.pack(side="left", padx=8)

        self._stop_btn = tk.Button(
            self._ctrl,
            text=_("btn_stop"),
            font=F["small_b"],
            bg=C["hl_deep"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            state="disabled",
            command=self.cancel_batch,
        )
        self._stop_btn.pack(side="right", padx=3, pady=6)
        tk.Button(
            self._ctrl,
            text=_("batch_btn_compare"),
            font=F["small_b"],
            bg=C["cmp_a"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._show_compare,
        ).pack(side="right", padx=3, pady=6)
        tk.Button(
            self._ctrl,
            text=_("batch_discard_all"),
            font=F["small_b"],
            bg=C["dis_bg"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._discard_all,
        ).pack(side="right", padx=(0, 3), pady=6)
        tk.Button(
            self._ctrl,
            text=_("batch_keep_all"),
            font=F["small_b"],
            bg=C["keep_bg"],
            fg="white",
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._keep_all,
        ).pack(side="right", padx=(0, 3), pady=6)

        # ── 网格容器（存引用 self._grid_host）────────────────
        self._grid_host = tk.Frame(self, bg=C["bg"])
        self._grid_host.pack(fill="both", expand=True, padx=4, pady=4)
        for c in range(COLS):
            self._grid_host.columnconfigure(c, weight=1)
        for r in range(ROWS):
            self._grid_host.rowconfigure(r, weight=1)

        for i in range(MAX_CELLS):
            cell = _Cell(self._grid_host, i, self)
            self._cells.append(cell)

        # ── 对比面板（初始不 pack，通过 show/hide 切换）──────
        self._cmp_frame = tk.Frame(self, bg=C["inset"])
        self._build_compare_pane()

        # ── 键盘快捷键 ────────────────────────────────────────
        self.bind("<Key-k>", lambda e: self._shortcut_keep())
        self.bind("<Key-d>", lambda e: self._shortcut_discard())
        self.bind("<Key-c>", lambda e: self._shortcut_compare())
        self.configure(takefocus=True)

    def _build_compare_pane(self):
        f = self._cmp_frame

        # 标题栏
        hdr = tk.Frame(f, bg=C["inset"], height=scaled(self, 40))
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text=_("batch_cmp_title"), font=F["btn"], bg=C["inset"], fg="white").pack(
            side="left", padx=12, pady=6
        )
        # ── 返回网格按钮（Fix-4: 点击后恢复 ctrl+grid_host）──
        tk.Button(
            hdr,
            text=_("batch_btn_back"),
            font=F["body"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._hide_compare,
        ).pack(side="right", padx=8, pady=5)
        tk.Button(
            hdr,
            text=_("batch_btn_swap"),
            font=F["body"],
            bg=C["purple_deep"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._swap_compare,
        ).pack(side="right", padx=(0, 4), pady=5)

        # 左右分屏
        split = tk.Frame(f, bg=C["bg"])
        split.pack(fill="both", expand=True)
        split.columnconfigure(0, weight=1)
        split.columnconfigure(2, weight=1)
        split.rowconfigure(0, weight=1)

        # 左（A）
        lw = tk.Frame(split, bg=C["bg"])
        lw.grid(row=0, column=0, sticky="nsew")
        tk.Label(lw, text=_("batch_cmp_label_a"), font=F["btn"], bg=C["cmp_a"], fg="white").pack(fill="x")
        self._cmp_cv_a = tk.Canvas(lw, bg=C["inset"], bd=0, highlightthickness=0)
        self._cmp_cv_a.pack(fill="both", expand=True)
        self._cmp_ph_a = None

        # 分隔线
        tk.Frame(split, bg=C["sep"], width=3).grid(row=0, column=1, sticky="ns")

        # 右（B）
        rw = tk.Frame(split, bg=C["bg"])
        rw.grid(row=0, column=2, sticky="nsew")
        tk.Label(rw, text=_("batch_cmp_label_b"), font=F["btn"], bg=C["cmp_b"], fg="white").pack(fill="x")
        self._cmp_cv_b = tk.Canvas(rw, bg=C["inset"], bd=0, highlightthickness=0)
        self._cmp_cv_b.pack(fill="both", expand=True)
        self._cmp_ph_b = None

        for cv in [self._cmp_cv_a, self._cmp_cv_b]:
            cv.bind("<Configure>", lambda e, c=cv: self._render_cmp_side(c))

    # ── 批量控制 ─────────────────────────────────────────────
    def start_batch(self, n: int, params: dict, translate_fn, generate_fn, save_fn, log_fn, on_keep_fn):
        if self._running:
            log_fn("⚠ 批量生成正在进行中，请等待完成后再次触发")
            return
        self._drop_unkept_variants()
        self._running = True
        self._params = dict(params or {})  # 快照：飞行中 app._batch_params 可能被单图生成覆写
        params = self._params  # 闭包统一读快照，绝不跟随 app._batch_params 变化
        self._batch_gen += 1  # 让所有旧批次挂起的 after() 回调失效
        self._n = min(max(1, n), MAX_CELLS)
        self._done_cnt = 0
        self._on_keep = on_keep_fn
        self._cmp_a = self._cmp_b = None

        # JOB-001: 本批次的取消令牌；generate_fn 支持时才传入
        from services.generation.cancellation import CancellationToken

        self._batch_token = CancellationToken()
        try:
            self._gen_accepts_token = "token" in inspect.signature(generate_fn).parameters
        except (TypeError, ValueError):
            self._gen_accepts_token = False
        try:
            self._trans_accepts_token = "token" in inspect.signature(translate_fn).parameters
        except (TypeError, ValueError):
            self._trans_accepts_token = False
        set_enabled(self._stop_btn, True)

        # Fix-4: 确保先回到网格视图（避免对比面板遮盖网格）
        self._hide_compare()

        # 重置所有格
        for cell in self._cells:
            cell.reset()
            if cell.idx < self._n:
                cell.frame.grid()
            else:
                cell.frame.grid_remove()

        self._progress_lbl.config(text=_("batch_progress_generating", done=0, total=self._n))

        from services.translation import needs_translation

        # ── 翻译：单次执行，加锁防并发重复翻译 ──────────────────
        # 所有线程共享同一个 params dict，使用 threading.Lock 保证
        # translate 只调用一次，后续线程复用结果。
        import threading as _th

        _trans_lock = _th.Lock()
        _trans_done = _th.Event()

        def _ensure_translated():
            """线程安全地确保 params['translated'] 已完成翻译。"""
            prompt = params["prompt"]
            # 快速检查（无锁）
            if params.get("translated"):
                return params["translated"]
            with _trans_lock:
                # 双重检查（持锁后再判断）
                if params.get("translated"):
                    return params["translated"]
                if needs_translation(prompt):
                    trans_kw = {"token": self._batch_token} if self._trans_accepts_token else {}
                    result = translate_fn(prompt, params["cfg"], log_fn, **trans_kw)
                    params["translated"] = result
                else:
                    params["translated"] = prompt
            return params["translated"]

        def _gen_one(cell_idx: int):
            import copy as _copy
            import random as _r

            # 本批次的令牌与版本号：错峰等待、生成、过期判断都认这一份，
            # 不能在等待结束后再读 self._batch_token（届时可能已换成新批次的）
            token = self._batch_token
            gen = self._batch_gen

            # ── 根据质量模式确定请求间距 ──────────────────────────
            # standard：1.2s 间距（比原 0.8s 更大，减少并发限速）
            # high：    2.0s 间距（HQ 模式请求本身耗时更长，无需过密）
            # 目的：避免瞬间并发触发 API 速率限制 → 自动 fallback 到劣质模型
            base_cfg = params.get("cfg", {})
            variant_qual = base_cfg.get("variant_quality", "high")
            stagger_sec = 2.0 if variant_qual == "high" else 1.2
            # 错峰等待用令牌等待而不是纯 sleep：点「停止」后最后一格不必
            # 再空等十来秒才变成「已取消」
            if token.wait(cell_idx * stagger_sec):
                self.after(
                    0, lambda c=self._cells[cell_idx], g=gen: self._on_cell_error(c, _("batch_status_cancelled"), g)
                )
                return

            # ── 每张图使用独立随机 seed，确保变体多样性 ──────────
            seed = _r.randint(0, 2_147_483_647)

            # ── 注入高质量模式标志（deep copy cfg，不修改原始对象）──
            # variant_hq=True 告知各 provider 使用更高步数/更好模型
            hq_cfg = _copy.copy(base_cfg)
            if variant_qual == "high":
                hq_cfg["variant_hq"] = True

            # ── 翻译（线程安全，只翻译一次）──────────────────────
            try:
                translated = _ensure_translated()
            except Exception as te:
                log_fn(f"  ⚠ 翻译失败，使用原文: {te}")
                translated = params["prompt"]

            cell = self._cells[cell_idx]
            self.after(0, lambda c=cell, g=gen: c.set_loading() if g == self._batch_gen else None)

            try:
                gen_kw = {"token": token} if self._gen_accepts_token else {}
                data, used = generate_fn(
                    translated,
                    params["w"],
                    params["h"],
                    seed,
                    hq_cfg,  # 传入注入了 variant_hq 的 cfg
                    provider_order=params["porder"],
                    status_cb=lambda s: None,
                    log_cb=log_fn,
                    **gen_kw,
                )
                path = save_fn(
                    data,
                    params["prompt"],
                    seed=seed,
                    provider=used,
                    translated=translated,
                    size=f"{params['w']}x{params['h']}",
                )
                if gen != self._batch_gen:
                    # 批次在生成期间被重置：这张图不会再进界面，不留成孤儿文件
                    if not _remove_variant_file(path) and os.path.exists(path):
                        log_fn(f"⚠ 批次已重置后晚到的变体文件未能移入回收站，保留在: {path}")
                    return
                self.after(0, lambda c=cell, d=data, p=path, u=used, g=gen: self._on_cell_done(c, d, p, u, g))
            except GenerationCancelled:
                self.after(0, lambda c=cell, g=gen: self._on_cell_error(c, _("batch_status_cancelled"), g))
            except Exception as ex:
                log_fn(f"❌ 变体 #{cell_idx + 1} 失败: {ex}")
                self.after(0, lambda c=cell, e=short_error_text(ex), g=gen: self._on_cell_error(c, e, g))

        for i in range(self._n):
            threading.Thread(target=_gen_one, args=(i,), daemon=True).start()

    def cancel_batch(self) -> None:
        """取消当前批次：打断所有在飞生成（≤500ms 内停止等待/轮询）。"""
        if self._batch_token is not None:
            self._batch_token.cancel()
        set_enabled(self._stop_btn, False)
        self._progress_lbl.config(text=_("batch_progress_cancelling"))

    def _on_cell_done(self, cell, data, path, used, gen=None):
        if gen is not None and gen != self._batch_gen:
            return  # 旧批次的 stale 回调，直接忽略
        cell.set_done(data, path, used)
        self._done_cnt += 1
        self._check_batch_progress()

    def _on_cell_error(self, cell, msg, gen=None):
        """出错也计入完成数，确保 _running 能正确重置。"""
        if gen is not None and gen != self._batch_gen:
            return
        cell.set_error(msg)
        self._done_cnt += 1
        self._check_batch_progress()

    def _check_batch_progress(self):
        if self._done_cnt < self._n:
            self._progress_lbl.config(text=_("batch_progress_generating", done=self._done_cnt, total=self._n))
        else:
            self._running = False
            set_enabled(self._stop_btn, False)
            err_cnt = sum(1 for c in self._cells[: self._n] if c.state == "error")
            if err_cnt:
                self._progress_lbl.config(text=_("batch_progress_partial", ok=self._n - err_cnt, fail=err_cnt))
            else:
                self._progress_lbl.config(text=_("batch_progress_done", n=self._n))

    def reset(self):
        """完全重置面板（Fix-4: 先 hide_compare 恢复布局）。"""
        self._hide_compare()  # 确保 ctrl+grid_host 可见
        if self._batch_token is not None:
            self._batch_token.cancel()  # 旧批次的在飞请求立即中断，不再白跑
        self._batch_gen += 1  # 旧批次挂起的回调全部作废
        self._drop_unkept_variants()
        self._running = False  # 允许新批次启动
        self._cmp_a = self._cmp_b = None
        self._progress_lbl.config(text="")
        for cell in self._cells:
            cell.reset()
            cell.frame.grid()  # 恢复所有格显示

    def _drop_unkept_variants(self):
        # 清掉「已生成但既没保留也没丢弃」的变体文件。保留是变体入库的唯一
        # 路径，这类文件不在历史库里；格子一被重置用户就再也看不到它们，
        # 留在磁盘上只会一直占空间（进回收站，仍可找回）。
        viewing = getattr(self.app, "cur_path", None)
        # 上一轮因为正在预览而留下的文件：预览已经换到别的图，现在清理
        for path in list(self._viewed_variant_paths):
            if not _same_file(path, viewing):
                self._viewed_variant_paths.discard(path)
                self._remove_variant_file_async(path, None)
        stale = [cell for cell in self._cells if cell.state == "done" and cell.path]
        dropped = 0
        for cell in stale:
            if _same_file(cell.path, viewing):
                self._defer_viewed_variant(cell.path, cell.idx + 1)
                cell.path = None
            else:
                self._discard_cell(cell)
                dropped += 1
        if dropped > 1:
            self.app._log(f"🧹 清理 {dropped} 个未保留的变体文件")

    # ── 保留 / 丢弃 ──────────────────────────────────────────
    # 保留变体到历史记录；返回是否成功。
    #  · 写库前先确认图片文件真实存在；文件缺失时用内存里的原始字节重新
    #    保存一份，避免历史里出现打不开的死路径。
    #  · 把 add_entry() 返回的完整 entry 传给 on_keep，主界面可直接自动
    #    预览并高亮这条记录。
    #  · 任何一步失败都返回 False 并提示用户，由调用方保持格子原状态。
    def _keep_cell(self, cell) -> bool:
        import os

        from data.repository import add_entry

        params = self._params if self._params is not None else (self.app._batch_params or {})
        prompt = params.get("prompt", "")
        translated = params.get("translated", "")

        def _fail(reason_key: str, detail: str = "") -> bool:
            self.app._log(f"⚠ 保留失败 [{reason_key}] 变体 #{cell.idx + 1} {detail}")
            self.app._toast(_("batch_keep_failed", cell=cell.idx + 1, reason=_(reason_key)), "error")
            return False

        # ── 1. 确保图片文件真实存在 ──────────────────────────────
        path = cell.path

        if not path or not os.path.exists(path):
            # 原始文件不存在：用内存中的 bytes 重新保存一份
            if not cell.data:
                return _fail("batch_keep_failed_nodata")
            try:
                from services.image_service import save_image_file

                path = save_image_file(cell.data, prompt or "variant", provider=cell.used, translated=translated)
                cell.path = path  # 同步更新 cell 内记录
                self.app._log(f"  ⚠ 原始文件缺失，重新保存至: {path}")
            except Exception as e:
                return _fail("batch_keep_failed_resave", f"{type(e).__name__}: {e}")
        # ── 2. 写入数据库，获得完整 entry（含 id / image_path）─────
        try:
            entry = add_entry(prompt, translated, path, cell.used)
        except Exception as e:
            return _fail("batch_keep_failed_db", f"{type(e).__name__}: {e}")

        self.app._log(f"✅ 保留变体 #{cell.idx + 1}: {path}")

        # ── 3. 将完整 entry 传给回调，主界面可直接预览 ─────────────
        # 记录已经入库：回调异常不能让调用方以为保留失败而重试，造成重复入库
        if self._on_keep:
            try:
                self._on_keep(entry)
            except Exception as e:
                self.app._log(f"⚠ 保留后的界面刷新异常（记录已入库）: {e}")
        return True

    def _discard_cell(self, cell):
        # 修复 #5：从对比槽移除，防止对比模式展示已丢弃的图片
        if self._cmp_a is cell:
            self._cmp_a = None
        if self._cmp_b is cell:
            self._cmp_b = None
        # 修复 #8：后台线程删除文件，避免主线程同步 I/O 阻塞
        if cell.path:
            path, cell.path = cell.path, None
            if _same_file(path, getattr(self.app, "cur_path", None)):
                self._defer_viewed_variant(path, cell.idx + 1)
            else:
                threading.Thread(target=self._remove_variant_file_async, args=(path, cell.idx + 1), daemon=True).start()
        self.app._log(f"✕ 丢弃变体 #{cell.idx + 1}")

    def _defer_viewed_variant(self, path: str, cell_no: int) -> None:
        # 用户正在预览这张未保留的变体：文件先留着。预览、另存、把它设为
        # 图生图参考图都还要用这个文件；从预览底下把它删掉，界面就会显示
        # 一张已经不存在的图。等预览换到别的图之后，下一次开始 / 重置批次
        # 时再清理（见 _drop_unkept_variants）。
        self._viewed_variant_paths.add(path)
        self.app._log(f"👁 变体 #{cell_no} 正在预览，文件暂不清理；预览换到其他图片后，下次生成变体时清理")

    def _remove_variant_file_async(self, path: str, cell_no: int | None) -> None:
        # 后台线程里把变体文件移入回收站；移不进去时文件留在原处，记一行
        # 日志。App._log 自己会把界面更新转回主线程，工作线程可以直接调用。
        if _remove_variant_file(path) or not os.path.exists(path):
            return
        if cell_no:
            self.app._log(f"⚠ 变体 #{cell_no} 的文件未能移入回收站，保留在原处: {path}")
        else:
            self.app._log(f"⚠ 晚到的变体文件未能移入回收站，保留在原处: {path}")

    def _keep_all(self):
        for cell in self._cells[: self._n]:
            if cell.state == "done":
                cell._keep()

    def _discard_all(self):
        for cell in self._cells[: self._n]:
            if cell.state == "done":
                cell._discard()

    # ── 键盘快捷键 ────────────────────────────────────────────
    def _shortcut_keep(self):
        """K 键：保留第一个「完成」状态的格。"""
        for cell in self._cells[: self._n]:
            if cell.state == "done":
                cell._keep()
                return

    def _shortcut_discard(self):
        """D 键：丢弃第一个「完成」或「出错」状态的格。"""
        for cell in self._cells[: self._n]:
            if cell.state in ("done", "error"):
                cell._discard()
                return

    def _shortcut_compare(self):
        """C 键：对第一个「完成」状态的格触发对比。"""
        for cell in self._cells[: self._n]:
            if cell.state == "done":
                self._toggle_cmp_cell(cell)
                return

    # ── 对比 ─────────────────────────────────────────────────
    def _toggle_cmp_cell(self, cell):
        if cell.cmp_role == "A":
            cell.mark_cmp(None)
            self._cmp_a = None
        elif cell.cmp_role == "B":
            cell.mark_cmp(None)
            self._cmp_b = None
        elif self._cmp_a is None:
            self._cmp_a = cell
            cell.mark_cmp("A")
        elif self._cmp_b is None:
            self._cmp_b = cell
            cell.mark_cmp("B")
        else:
            self._cmp_b.mark_cmp(None)
            self._cmp_b = cell
            cell.mark_cmp("B")

    def _show_compare(self):
        if self._cmp_a is None or self._cmp_b is None:
            from tkinter import messagebox

            messagebox.showinfo(_("dlg_tip"), _("dlg_batch_cmp_select"), parent=self.app.root)
            return
        if self._cmp_mode:
            return
        self._cmp_mode = True

        # Fix-4: 隐藏 ctrl + grid_host，显示 cmp_frame
        self._ctrl.pack_forget()
        self._grid_host.pack_forget()
        self._cmp_frame.pack(fill="both", expand=True)

        # 渲染图片（延迟一帧等 canvas 完成布局）
        self.after(50, lambda: self._draw_cmp_image(self._cmp_cv_a, self._cmp_a))
        self.after(50, lambda: self._draw_cmp_image(self._cmp_cv_b, self._cmp_b))

    def _hide_compare(self):
        """Fix-4: 正确恢复 ctrl + grid_host 布局。"""
        if not self._cmp_mode and self._cmp_frame not in self.pack_slaves():
            return  # 已经在网格视图，无需操作
        self._cmp_mode = False
        self._cmp_frame.pack_forget()
        # 按原始顺序重新 pack
        self._ctrl.pack(fill="x")
        self._ctrl.pack_propagate(False)
        self._grid_host.pack(fill="both", expand=True, padx=4, pady=4)

    def _swap_compare(self):
        self._cmp_a, self._cmp_b = self._cmp_b, self._cmp_a
        if self._cmp_a:
            self._cmp_a.mark_cmp("A")
        if self._cmp_b:
            self._cmp_b.mark_cmp("B")
        self._draw_cmp_image(self._cmp_cv_a, self._cmp_a)
        self._draw_cmp_image(self._cmp_cv_b, self._cmp_b)

    def _draw_cmp_image(self, cv, cell):
        if cell is None or cell.img_obj is None:
            return
        cv.update_idletasks()
        cw = cv.winfo_width() or 400
        ch = cv.winfo_height() or 500
        img = cell.img_obj.copy()
        img.thumbnail((cw - 4, ch - 4), Image.LANCZOS)
        ph = ImageTk.PhotoImage(img)
        if cv is self._cmp_cv_a:
            self._cmp_ph_a = ph
        else:
            self._cmp_ph_b = ph
        cv.delete("all")
        cv.create_image(cw // 2, ch // 2, image=ph, anchor="center")

    def _render_cmp_side(self, cv):
        cell = self._cmp_a if cv is self._cmp_cv_a else self._cmp_b
        if cell and cell.img_obj:
            self._draw_cmp_image(cv, cell)

    def _open_cell_viewer(self, cell):
        if cell.data and cell.path:
            self.app._cur_bytes = cell.data
            self.app.cur_path = cell.path
            self.app._open_viewer()
