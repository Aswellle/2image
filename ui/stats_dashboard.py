"""
ui/stats_dashboard.py — 统计仪表板
"""

import os
import threading

import tkinter as tk
from tkinter import ttk
from datetime import datetime, date as _date, timedelta as _td

from config.fonts import F
from config.ui_geometry import fit_to_workarea, scaled, ui_scale
from config.theme import C, tag_color
from ui.icons import glyph, icon_font
from ui.components import wheel_steps
from config.i18n import _, get_language
from data.repository import (
    get_generation_streak,
    get_stats,
    get_year_heatmap,
    get_available_years,
    get_year_stats,
)
from services.generation.budget import (
    daily_budget,
    estimate_history_cost,
    overage_daily_budget,
    spent_today,
    spent_today_overage,
)


# 热力图色阶（6 级）：0 级 = 当天没有生成，取主题的分隔线色，与近 7 天
# 趋势图里「无数据」的空柱同色；1–5 级 = 深色主题的青绿渐变
HEAT = [C["sep"], "#0e3d2e", "#0a6647", "#0ea86e", "#4ecca3", "#a7f3d0"]


class StatsDashboard:
    """统计仪表板 Toplevel 窗口。"""

    def __init__(self, parent: tk.Tk, app):
        self.app = app

        # ── 颜色常量 ────────────────────────────────────────────
        BG = C["bg"]
        PANEL = C["card"]
        BORDER = C["sep"]
        TXT = C["text"]
        SUB = C["text_muted"]
        OK = C["ok"]
        HL = C["hl_deep"]  # 刷新 / 导出按钮的白字底色
        ACC = C["cmp_a"]

        CN_MONTHS = [
            _("stats_month_1"),
            _("stats_month_2"),
            _("stats_month_3"),
            _("stats_month_4"),
            _("stats_month_5"),
            _("stats_month_6"),
            _("stats_month_7"),
            _("stats_month_8"),
            _("stats_month_9"),
            _("stats_month_10"),
            _("stats_month_11"),
            _("stats_month_12"),
        ]
        CN_WEEKS = [
            _("stats_week_0"),
            _("stats_week_1"),
            _("stats_week_2"),
            _("stats_week_3"),
            _("stats_week_4"),
            _("stats_week_5"),
            _("stats_week_6"),
        ]  # Mon=0…Sun=6

        def _heat_level(cnt: int) -> int:
            if cnt == 0:
                return 0
            if cnt == 1:
                return 1
            if cnt <= 3:
                return 2
            if cnt <= 6:
                return 3
            if cnt <= 9:
                return 4
            return 5

        # ── 窗口 ────────────────────────────────────────────────
        win = tk.Toplevel(parent)
        self.win = win
        win.title(_("stats_title"))
        win.configure(bg=BG)
        win.resizable(True, True)
        # 最小尺寸同样钳制到屏幕：小屏/高缩放下窗口被 fit_to_workarea 缩小后，
        # 未钳制的 minsize 会把它重新撑出屏幕（导出按钮落到屏幕外）
        win.minsize(*fit_to_workarea(win, scaled(win, 1000), scaled(win, 660)))
        win.update_idletasks()
        # 窗口几何按缩放系数放大并钳制屏幕
        sw, shh = fit_to_workarea(win, scaled(win, 1100), scaled(win, 760))
        x = parent.winfo_x() + (parent.winfo_width() - sw) // 2
        y = parent.winfo_y() + (parent.winfo_height() - shh) // 2
        win.geometry(f"{sw}x{shh}+{max(0, x)}+{max(0, y)}")

        # ── 顶部标题栏 ──────────────────────────────────────────
        hdr = tk.Frame(win, bg=C["empty"], height=scaled(win, 52))
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text=_("stats_title"), font=F["disp"], bg=C["empty"], fg=TXT, padx=20).pack(side="left", pady=12)
        refresh_btn = tk.Button(
            hdr,
            text=_("stats_refresh"),
            font=F["body_b"],
            bg=HL,
            fg="white",
            bd=0,
            padx=14,
            pady=4,
            cursor="hand2",
            relief="flat",
            command=lambda: _refresh_all(),
        )
        refresh_btn.pack(side="right", padx=16, pady=10)
        # 导出按钮组（分享图 / CSV），位于刷新按钮左侧
        export_img_btn = tk.Button(
            hdr,
            text=_("stats_export_image"),
            font=F["body"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            relief="flat",
            command=self._export_share_image,
        )
        export_img_btn.pack(side="right", pady=10)
        export_csv_btn = tk.Button(
            hdr,
            text=_("stats_export_csv"),
            font=F["body"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            relief="flat",
            command=self._export_csv,
        )
        export_csv_btn.pack(side="right", padx=(0, 8), pady=10)
        # 刷新时间：就地刷新时同步更新，窗口不再销毁重建
        self._upd_lbl = tk.Label(
            hdr,
            text=_("stats_updated_at", time=datetime.now().strftime("%H:%M:%S")),
            font=F["small"],
            bg=C["empty"],
            fg=SUB,
        )
        self._upd_lbl.pack(side="right", padx=4, pady=10)

        tk.Frame(win, bg=BORDER, height=1).pack(fill="x")

        # ── 双栏主布局（左：主内容  右：年份选择）──────────────
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True)

        # 右侧年份面板（固定宽 86px）
        right_rail = tk.Frame(body, bg=C["empty"], width=86)
        right_rail.pack(side="right", fill="y")
        right_rail.pack_propagate(False)
        tk.Frame(body, bg=BORDER, width=1).pack(side="right", fill="y")

        # 左：可滚动内容
        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        scroll_fo = tk.Frame(left, bg=BG)
        scroll_fo.pack(fill="both", expand=True)
        main_cv = tk.Canvas(scroll_fo, bg=BG, bd=0, highlightthickness=0)
        vsb = ttk.Scrollbar(scroll_fo, orient="vertical", command=main_cv.yview)
        main_cv.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        main_cv.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(main_cv, bg=BG)
        _cwin = main_cv.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: main_cv.configure(scrollregion=main_cv.bbox("all")))
        main_cv.bind("<Configure>", lambda e: main_cv.itemconfig(_cwin, width=e.width))

        # 滚轮绑在窗口自身。bind_all 是进程级的唯一槽位：配置向导、对比窗
        # 一开一关就会把它冲掉或解绑，看板的滚动随之失效；Toplevel 级绑定
        # 经 bindtags 对窗口内所有控件生效，随窗口销毁自动消失。
        _wheel_acc = [0.0]  # 滚轮不足一格的增量累计器

        def _scroll(ev):
            try:
                path = str(ev.widget)
                if path == str(vsb):
                    return  # 滚动条有自己的类绑定，再滚一次会变成双倍速度
                if not path.startswith(str(win)):
                    return  # 仅响应本窗口内的滚轮，不劫持其他窗口
                steps = wheel_steps(_wheel_acc, ev.delta)
                if steps:
                    main_cv.yview_scroll(steps, "units")
            except tk.TclError:
                pass

        def _scroll_lin(ev):
            try:
                path = str(ev.widget)
                if path == str(vsb):
                    return
                if not path.startswith(str(win)):
                    return
                main_cv.yview_scroll(-1 if ev.num == 4 else 1, "units")
            except tk.TclError:
                pass

        def _close_win():
            _hide_tip()  # 悬停提示定时器/单例窗一并收掉
            win.destroy()

        win.bind("<MouseWheel>", _scroll)
        win.bind("<Button-4>", _scroll_lin)
        win.bind("<Button-5>", _scroll_lin)
        win.protocol("WM_DELETE_WINDOW", _close_win)
        win.bind("<Escape>", lambda _e: _close_win())

        PX = 24  # 水平内边距

        # ── 辅助：分区标题 ──────────────────────────────────────
        def _sec_title(icon: str, text: str, sub: str = ""):
            fr = tk.Frame(inner, bg=C["panel"], highlightbackground=BORDER, highlightthickness=1)
            fr.pack(fill="x", padx=PX, pady=(20, 0))
            row = tk.Frame(fr, bg=C["panel"])
            row.pack(fill="x", padx=14, pady=8)
            tk.Label(row, text=f"{icon}  {text}", font=F["h2"], bg=C["panel"], fg=TXT).pack(side="left")
            # 始终创建副标题 Label：后台查询完成后可就地回填（连续天数等）
            sub_lbl = tk.Label(row, text=sub, font=F["small_i"], bg=C["panel"], fg=SUB)
            sub_lbl.pack(side="left", padx=10)
            return sub_lbl

        # ════════════════════════════════════════════════════════
        #   ① 汇总数字卡片（容器 + 可重绘函数，供就地刷新复用）
        # ════════════════════════════════════════════════════════
        cards_f = tk.Frame(inner, bg=BG)
        cards_f.pack(fill="x", padx=PX, pady=(20, 0))
        for i in range(6):
            cards_f.columnconfigure(i, weight=1)

        def _render_summary(stats: dict):
            for w in cards_f.winfo_children():
                w.destroy()
            fav_rate = f"{round(stats['favorites'] / max(stats['total'], 1) * 100)}%"
            card_data = [
                ("image", _("stats_total_images"), stats["total"], "#0c2f5c", "#93c5fd"),
                ("star_fill", _("stats_favorites"), stats["favorites"], "#3b0764", "#c4b5fd"),
                ("star_outline", _("stats_fav_rate"), fav_rate, C["purple_deep"], C["purple_soft"]),
                ("sun", _("stats_today"), stats["today"], "#052e16", "#6ee7b7"),
                ("calendar", _("stats_last_7d"), stats["week"], "#451a03", "#fcd34d"),
                ("clock", _("stats_last_30d"), stats.get("month", 0), "#1e1b4b", "#a5b4fc"),
            ]
            for col, (icon, label, value, bg_c, txt_c) in enumerate(card_data):
                cell = tk.Frame(cards_f, bg=bg_c, highlightbackground=BORDER, highlightthickness=1)
                cell.grid(row=0, column=col, padx=5, pady=4, sticky="nsew")
                tk.Label(cell, text=glyph(icon), font=icon_font(18), bg=bg_c, fg=txt_c).pack(pady=(12, 2))
                tk.Label(cell, text=str(value), font=F["display_b"], bg=bg_c, fg="white").pack(pady=0)
                tk.Label(cell, text=label, font=F["body"], bg=bg_c, fg=txt_c).pack(pady=(2, 12))
            # 空库 onboarding：解释看板为何是零值并指明数据来源
            if not stats["total"]:
                tk.Label(cards_f, text=_("stats_empty_hint"), font=F["body_i"], bg=BG, fg=SUB).grid(
                    row=1, column=0, columnspan=6, sticky="w", pady=(6, 0)
                )

        # ════════════════════════════════════════════════════════
        #   ② GitHub 风格全年热力图
        # ════════════════════════════════════════════════════════
        _sec_title("🔥", _("stats_heatmap_title"), _("stats_heatmap_subtitle"))

        # 热力图外框容器
        hmap_outer = tk.Frame(inner, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        hmap_outer.pack(fill="x", padx=PX, pady=(8, 0))

        # 年份信息栏（热力图顶部）
        hmap_info = tk.Frame(hmap_outer, bg=PANEL)
        hmap_info.pack(fill="x", padx=16, pady=(10, 4))
        self._hmap_year_lbl = tk.Label(hmap_info, text="", font=F["btn"], bg=PANEL, fg=TXT)
        self._hmap_year_lbl.pack(side="left")
        self._hmap_stat_lbl = tk.Label(hmap_info, text="", font=F["small"], bg=PANEL, fg=SUB)
        self._hmap_stat_lbl.pack(side="left", padx=12)

        # Canvas 外层（加一层 Frame 让 canvas 自适应宽度）
        hmap_cv_host = tk.Frame(hmap_outer, bg=PANEL)
        hmap_cv_host.pack(fill="x", padx=10, pady=(0, 4))

        # 热力图尺寸常量：96dpi 基准值，随窗口缩放系数放大，与字体同一比例——
        # 字体放大而几何不变时，月份标签顶部会被画布上缘裁掉，中文图例「较少」
        # 的左缘也被裁。格子边长随可用宽度在 CELL_MIN~CELL_MAX 之间收缩：按上限
        # 固定时整张图约 850px 宽，小屏 / 高缩放下 1 月与 12 月会被裁掉
        CELL_MAX = scaled(win, 12)  # 格子边长上限
        CELL_MIN = scaled(win, 6)
        GAP_S = scaled(win, 3)  # 间距
        WEEKS_S = 53
        # 中文星期为单字；英文三字符标签更宽，标签列同步加宽，左缘才不会被画布裁切
        WLABEL_W = scaled(win, 44 if get_language() == "en" else 32)
        TOP_M = scaled(win, 24)  # 顶部月份标签高度
        BOT_M = scaled(win, 28)  # 底部图例高度
        PAD_R = scaled(win, 20)  # 最后一列之后的留白
        LEG_GAP = scaled(win, 2)  # 图例色块间距
        RING_W = 1.5 * ui_scale(win)  # 今日描边宽度
        _hm = {"cell": CELL_MAX, "last": None, "host": 0}

        def _heatmap_width(cell: int) -> int:
            return WLABEL_W + WEEKS_S * (cell + GAP_S) + PAD_R

        # 按容器宽度收缩格子，保证 53 列（12 个月）完整落在窗口内；边长有变化时返回 True
        def _fit_heatmap_cell(host_width: int) -> bool:
            host_width = int(host_width)
            if host_width <= 1:  # 还没排版
                return False
            _hm["host"] = host_width
            avail = host_width - WLABEL_W - PAD_R - WEEKS_S * GAP_S
            cell = max(CELL_MIN, min(CELL_MAX, avail // WEEKS_S))
            if cell == _hm["cell"]:
                return False
            _hm["cell"] = cell
            return True

        hmap_cv = tk.Canvas(
            hmap_cv_host,
            bg=PANEL,
            bd=0,
            highlightthickness=0,
            width=_heatmap_width(CELL_MAX),
            height=TOP_M + 7 * (CELL_MAX + GAP_S) + GAP_S + BOT_M,
        )
        # 宽面板内居中：画布背景与面板同色，右侧留白不再显得失衡
        hmap_cv.pack(anchor="center", pady=(2, 6))

        # 悬浮提示框（单例，复用）
        tip_win = [None]
        tip_after = [None]

        def _show_tip(x_root, y_root, text):
            _hide_tip()
            tw = tk.Toplevel(win)
            tw.overrideredirect(True)
            tw.attributes("-topmost", True)
            tw.configure(bg=C["empty"])
            fr = tk.Frame(tw, bg=C["purple"], highlightthickness=1)
            fr.pack(fill="both", expand=True)
            tk.Label(fr, text=text, font=F["small"], bg=C["empty"], fg=TXT, padx=10, pady=5).pack()
            tw.update_idletasks()
            # 贴近鼠标右下，越界时翻到另一侧并钳回屏内（与词库悬浮说明同规则）
            px, py = x_root + 14, y_root + 14
            tw_w, tw_h = tw.winfo_reqwidth(), tw.winfo_reqheight()
            if px + tw_w > tw.winfo_screenwidth() - 6:
                px = x_root - tw_w - 14
            if py + tw_h > tw.winfo_screenheight() - 6:
                py = y_root - tw_h - 14
            tw.geometry(f"+{max(2, px)}+{max(2, py)}")
            tip_win[0] = tw

        def _hide_tip(_=None):
            if tip_after[0]:
                try:
                    win.after_cancel(tip_after[0])
                except Exception:
                    pass
                tip_after[0] = None
            if tip_win[0]:
                try:
                    tip_win[0].destroy()
                except Exception:
                    pass
                tip_win[0] = None

        # ── 绘制热力图 ──────────────────────────────────────────
        def _draw_heatmap(year: int, heatmap_data: dict, ystats: dict):
            _hm["last"] = (year, heatmap_data, ystats)
            if _hm["host"] <= 1:
                _fit_heatmap_cell(hmap_cv_host.winfo_width())  # 容器已排好版而尚未收到 Configure
            cs = _hm["cell"]  # 格子边长
            step = cs + GAP_S
            hmap_cv.configure(width=_heatmap_width(cs), height=TOP_M + 7 * step + GAP_S + BOT_M)
            hmap_cv.delete("all")
            _hide_tip()

            total_year = ystats["total"]

            # 更新年份标签
            self._hmap_year_lbl.config(text=_("stats_year_total", year=year, count=total_year))
            bm = ystats.get("best_month")
            bd = ystats.get("best_day")
            stat_parts = []
            # 月份用界面上同一套月份名（12月 / Dec）；英文文案里给裸数字会读成「month: 12」
            if bm:
                stat_parts.append(_("stats_best_month", month=CN_MONTHS[int(bm["m"][5:7]) - 1], count=bm["cnt"]))
            if bd:
                stat_parts.append(_("stats_best_day", date=bd["d"][5:], count=bd["cnt"]))
            self._hmap_stat_lbl.config(text="  ·  ".join(stat_parts))

            jan1 = _date(year, 1, 1)
            dow = jan1.weekday()  # Mon=0
            grid_start = jan1 - _td(days=dow)

            # 月份标签
            for m in range(1, 13):
                first = _date(year, m, 1)
                offset = (first - grid_start).days
                col_idx = offset // 7
                x = WLABEL_W + col_idx * step
                hmap_cv.create_text(
                    x, TOP_M - scaled(win, 8), text=CN_MONTHS[m - 1], fill=SUB, font=F["tiny"], anchor="sw"
                )

            # 星期标签（只显示 一 三 五 —— 奇数行）
            for row_i in range(7):
                if row_i % 2 == 0:  # 0=一 2=三 4=五 6=日
                    y = TOP_M + row_i * step + cs // 2
                    hmap_cv.create_text(
                        WLABEL_W - scaled(win, 6), y, text=CN_WEEKS[row_i], fill=SUB, font=F["tiny"], anchor="e"
                    )

            # 绘制格子：只画所选年份内的日子。上一年落在第一列的几天此前也画成
            # 空格子——它们不属于本年、没有悬浮提示，还会被读成那几天没生成
            dec31 = _date(year, 12, 31)
            d = jan1
            cell_ids = {}  # canvas_id → (date_str, cnt)

            while d <= dec31:
                offset = (d - grid_start).days
                col_idx = offset // 7
                row_idx = d.weekday()  # Mon=0 … Sun=6
                date_str = d.strftime("%Y-%m-%d")
                cnt = heatmap_data.get(date_str, 0)
                level = _heat_level(cnt)

                x0 = WLABEL_W + col_idx * step
                y0 = TOP_M + row_idx * step
                x1 = x0 + cs
                y1 = y0 + cs

                # 是否当天
                is_today = d == _date.today()
                # 今日且有数据：紫色描边标记今天。空格子不加标记（历史上紫色
                # 今日框落在空格子上，被当成样式污染）；其余格子一律平涂不描边，
                # 空格子与有数据的格子是同一种画法，只靠填充色区分
                if is_today and level > 0:
                    outline = C["purple"]
                    width = RING_W
                else:
                    outline = ""
                    width = 0

                cid = hmap_cv.create_rectangle(
                    x0, y0, x1, y1, fill=HEAT[level], outline=outline, width=width, tags="cell"
                )
                cell_ids[cid] = (date_str, cnt)

                d += _td(days=1)

            # hover 事件
            def _on_enter(ev):
                cid = hmap_cv.find_withtag("current")
                if not cid:
                    return
                info = cell_ids.get(cid[0])
                if info is None:
                    return
                ds, cnt = info
                wday_i = _date.fromisoformat(ds).weekday()
                tip_text = (
                    f"{ds}  {_('stats_weekday_prefix', day=CN_WEEKS[wday_i])}\n" + _("stats_generated_count", count=cnt)
                    if cnt
                    else f"{ds}  {_('stats_weekday_prefix', day=CN_WEEKS[wday_i])}\n" + _("stats_no_records")
                )

                def _do_show():
                    _show_tip(ev.x_root, ev.y_root, tip_text)

                if tip_after[0]:
                    try:
                        win.after_cancel(tip_after[0])
                    except Exception:
                        pass
                tip_after[0] = win.after(300, _do_show)

            def _on_leave(ev):
                if tip_after[0]:
                    try:
                        win.after_cancel(tip_after[0])
                    except Exception:
                        pass
                    tip_after[0] = None
                _hide_tip()

            hmap_cv.tag_bind("cell", "<Enter>", _on_enter)
            hmap_cv.tag_bind("cell", "<Leave>", _on_leave)

            # 图例
            legend_y = TOP_M + 7 * step + GAP_S + scaled(win, 8)
            legend_x = WLABEL_W
            hmap_cv.create_text(
                legend_x, legend_y + cs // 2, text=_("stats_less"), fill=SUB, font=F["tiny"], anchor="e"
            )
            lx = legend_x + scaled(win, 4)
            for lv, lc in enumerate(HEAT):
                hmap_cv.create_rectangle(
                    lx + lv * (cs + LEG_GAP),
                    legend_y,
                    lx + lv * (cs + LEG_GAP) + cs,
                    legend_y + cs,
                    fill=lc,
                    outline="",
                )
            end_x = lx + len(HEAT) * (cs + LEG_GAP) + scaled(win, 6)
            hmap_cv.create_text(end_x, legend_y + cs // 2, text=_("stats_more"), fill=SUB, font=F["tiny"], anchor="w")

        def _on_heatmap_resize(ev):
            # 窗口拖宽/拖窄：格子边长变化时按上次的数据重画。Configure 事件
            # 回调里 winfo_width() 仍是旧值，以事件携带的新宽度为准
            if _fit_heatmap_cell(ev.width) and _hm["last"] is not None:
                _draw_heatmap(*_hm["last"])

        hmap_cv_host.bind("<Configure>", _on_heatmap_resize)

        # 年份按钮组（右侧面板；每次重建重查可用年份，就地刷新后新年份即时可见）
        _sel_year = [datetime.now().year]
        _years_cache: list[int] = []

        def _build_year_buttons(years: list[int] | None = None):
            if years is not None:
                _years_cache[:] = years
            for w in right_rail.winfo_children():
                w.destroy()
            tk.Label(right_rail, text=_("stats_year"), font=F["small_b"], bg=C["empty"], fg=SUB, pady=10).pack(fill="x")
            tk.Frame(right_rail, bg=BORDER, height=1).pack(fill="x")
            for yr in _years_cache:
                is_sel = yr == _sel_year[0]
                btn = tk.Button(
                    right_rail,
                    text=str(yr),
                    font=(F["_sans"], 11, "bold" if is_sel else ""),
                    bg=ACC if is_sel else C["empty"],
                    fg="white" if is_sel else SUB,
                    bd=0,
                    pady=10,
                    cursor="hand2",
                    relief="flat",
                    command=lambda y=yr: _select_year(y),
                )
                btn.pack(fill="x")
                tk.Frame(right_rail, bg=BORDER, height=1).pack(fill="x")

        def _select_year(yr: int):
            _sel_year[0] = yr
            _build_year_buttons()  # 仅切换选中态，年份列表用缓存
            _load_stats(full=False, year=yr)

        _build_year_buttons()

        # ════════════════════════════════════════════════════════
        #   ②½ 近 7 天趋势柱状图 + 连续生成天数
        # ════════════════════════════════════════════════════════
        daily_sub_lbl = _sec_title("📊", _("stats_daily_title"), "")
        daily_host = tk.Frame(inner, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        daily_host.pack(fill="x", padx=PX, pady=(8, 0))
        # 画布与柱子的几何是 96dpi 基准值，随窗口缩放系数放大，与字体同一比例：
        # 只放大字体时，150% 下 7 个「MM-DD」日期标签各约 44px 宽，超过 46px 的
        # 柱距，首尾相接连成一串
        DAILY_W, DAILY_H = scaled(win, 342), scaled(win, 122)
        daily_cv = tk.Canvas(daily_host, bg=PANEL, bd=0, highlightthickness=0, width=DAILY_W, height=DAILY_H)
        daily_cv.pack(anchor="center", pady=(4, 6))

        def _render_daily(stats: dict):
            """7 根柱子：高度按当日张数比例，末柱（今天）紫色描边呼应热力图。"""
            daily_cv.delete("all")
            daily = stats["daily"]
            if not daily:
                return
            max_c = max((c for _, c in daily), default=0) or 1
            baseline = DAILY_H - scaled(win, 26)
            area = baseline - scaled(win, 26)  # 柱区可用高度
            pitch, bw = scaled(win, 46), scaled(win, 34)
            label_y = DAILY_H - scaled(win, 10)
            for i, (day, cnt) in enumerate(daily):
                x = scaled(win, 10) + i * pitch
                is_today = i == len(daily) - 1
                if cnt:
                    bar_h = max(scaled(win, 4), int(area * cnt / max_c))
                    daily_cv.create_rectangle(
                        x,
                        baseline - bar_h,
                        x + bw,
                        baseline,
                        fill=C["ok"],
                        outline=C["purple"] if is_today else "",
                        width=RING_W if is_today else 0,
                    )
                    daily_cv.create_text(
                        x + bw // 2,
                        baseline - bar_h - scaled(win, 7),
                        text=str(cnt),
                        fill=TXT,
                        font=F["tiny_b"],
                    )
                else:
                    stub = scaled(win, 2)
                    daily_cv.create_rectangle(x, baseline - stub, x + bw, baseline, fill=C["sep"], outline="")
                daily_cv.create_text(x + bw // 2, label_y, text=day, fill=SUB, font=F["tiny"])

        # ════════════════════════════════════════════════════════
        #   ③ 接口使用分布（容器 + 可重绘函数）
        # ════════════════════════════════════════════════════════
        # 年份选择器只作用于热力图：这里显式标注全时段口径，避免切年后误读
        _sec_title("📡", _("stats_provider_dist"), _("stats_scope_all_time"))
        pf = tk.Frame(inner, bg=BG)
        pf.pack(fill="x", padx=PX, pady=(8, 0))

        BAR_COLORS = [OK, "#60a5fa", "#a78bfa", "#fb923c", "#f472b6", "#34d399", "#fbbf24", "#f87171"]

        def _render_providers(stats: dict):
            for w in pf.winfo_children():
                w.destroy()
            if not stats["providers"]:
                tk.Label(pf, text=_("status_no_records"), font=F["body"], bg=BG, fg=SUB).pack(anchor="w", pady=12)
                return
            max_c = max(p["cnt"] for p in stats["providers"]) or 1
            for i, p in enumerate(stats["providers"]):
                # 固定四列：名称 → 比例条 → 调用次数徽章 → 百分比。
                # grid 的固定列宽能确保无论名称长短，每根横条都从同一个 x
                # 坐标开始；次数与百分比也不再互相挤占。
                row = tk.Frame(pf, bg=BG, height=46)
                row.pack(fill="x", pady=3)
                row.pack_propagate(False)
                row.grid_columnconfigure(0, minsize=260)
                row.grid_columnconfigure(1, weight=1)
                row.grid_columnconfigure(2, minsize=66)
                row.grid_columnconfigure(3, minsize=58)
                row.grid_rowconfigure(0, weight=1)

                prov_name = p["provider"]
                # 接口名拆分：provider/model 两段显示；即使供应商或模型名
                # 长度不同，也总是占同一块固定名称列。
                parts = prov_name.split("/")
                model_part = parts[-1] if len(parts) > 1 else prov_name
                prefix_part = "/".join(parts[:-1]) if len(parts) > 1 else ""

                name_fr = tk.Frame(row, bg=C["panel"])
                name_fr.grid(row=0, column=0, sticky="nsew")
                name_fr.grid_rowconfigure(0, weight=1)
                name_fr.grid_rowconfigure(1, weight=1)
                tk.Label(
                    name_fr, text=prefix_part, font=F["tiny"], bg=C["panel"], fg=C["text_muted"], anchor="e", padx=8
                ).grid(row=0, column=0, sticky="sew")
                tk.Label(
                    name_fr,
                    text=model_part,
                    font=F["body_b"],
                    bg=C["panel"],
                    fg=TXT,
                    anchor="e",
                    padx=8,
                    wraplength=244,
                ).grid(row=1, column=0, sticky="new")

                ratio = p["cnt"] / max_c
                bar_color = BAR_COLORS[i % len(BAR_COLORS)]
                bar_host = tk.Frame(row, bg=C["card"], height=24)
                bar_host.grid(row=0, column=1, sticky="ew", padx=(8, 8), pady=11)
                bar_host.grid_propagate(False)
                bar_fill = tk.Frame(bar_host, bg=bar_color)
                bar_fill.place(relx=0, rely=0, relwidth=ratio, relheight=1.0)

                # 次数是独立的固定宽度徽章，不再浮在进度条末端。
                count_badge = tk.Label(
                    row,
                    text=_("stats_count_suffix", count=p["cnt"]),
                    font=F["badge"],
                    bg=bar_color,
                    fg=C["ok_fg"],
                    anchor="center",
                    padx=6,
                )
                count_badge.grid(row=0, column=2, sticky="ew", padx=(0, 6), pady=9)

                pct = p["cnt"] / max(stats["total"], 1) * 100
                tk.Label(row, text=f"{pct:.0f}%", font=F["small"], bg=BG, fg=SUB, anchor="w").grid(
                    row=0, column=3, sticky="w"
                )

        # ════════════════════════════════════════════════════════
        #   ③½ 成本估算（历史估算 + 今日台账实值与预算进度）
        # ════════════════════════════════════════════════════════
        _sec_title("💰", _("stats_cost_title"), _("stats_cost_note"))
        cost_f = tk.Frame(inner, bg=BG)
        cost_f.pack(fill="x", padx=PX, pady=(8, 0))

        def _fmt_usd(v: float) -> str:
            return f"${v:.2f}"

        def _render_cost(est: dict):
            for w in cost_f.winfo_children():
                w.destroy()
            spent = spent_today(self.app.cfg)
            limit = daily_budget(self.app.cfg)

            # 顶部指标条：累计估算 / 付费张数 / 单图均价 / 今日（+预算）
            strip = tk.Frame(cost_f, bg=C["panel"], highlightbackground=BORDER, highlightthickness=1)
            strip.pack(fill="x", pady=(0, 4))
            today_text = (
                _("stats_cost_today_budget", spent=_fmt_usd(spent), limit=_fmt_usd(limit))
                if limit > 0
                else _("stats_cost_today", spent=_fmt_usd(spent))
            )
            cells = [
                (_fmt_usd(est["total"]), _("stats_cost_total_num")),
                (str(est["paid_count"]), _("stats_cost_paid_num")),
                (_fmt_usd(est["avg"]), _("stats_cost_avg_num")),
                (today_text, _("stats_cost_today_lbl")),
            ]
            for i, (val, lbl) in enumerate(cells):
                strip.grid_columnconfigure(i, weight=1)
                cell = tk.Frame(strip, bg=C["panel"])
                cell.grid(row=0, column=i, padx=6, pady=10, sticky="nsew")
                tk.Label(cell, text=val, font=F["mono_lg"], bg=C["panel"], fg=C["ok"]).pack()
                tk.Label(cell, text=lbl, font=F["small"], bg=C["panel"], fg=SUB).pack()

            overage_limit = overage_daily_budget(self.app.cfg)
            if overage_limit > 0:
                tk.Label(
                    cost_f,
                    text=_(
                        "stats_cost_overage_today",
                        spent=_fmt_usd(spent_today_overage(self.app.cfg)),
                        limit=_fmt_usd(overage_limit),
                    ),
                    font=F["small"],
                    bg=BG,
                    fg=SUB,
                    anchor="w",
                ).pack(fill="x", pady=(0, 6))

            if not est["by_provider"]:
                tk.Label(cost_f, text=_("stats_cost_no_paid"), font=F["body_i"], bg=BG, fg=SUB).pack(anchor="w", pady=8)
                return

            # 按花费降序的供应商条目（与接口分布同款四列结构）
            rows = sorted(est["by_provider"].items(), key=lambda kv: -kv[1]["usd"])
            max_usd = max((r["usd"] for _, r in rows), default=0) or 1
            from services.generation.provider_manifest import ALL_MANIFESTS, RETIRED_PROVIDER_NAMES

            for pid, info in rows:
                manifest = ALL_MANIFESTS.get(pid)
                name = manifest.name if manifest else RETIRED_PROVIDER_NAMES.get(pid, pid)
                ratio = info["usd"] / max_usd
                row = tk.Frame(cost_f, bg=BG, height=40)
                row.pack(fill="x", pady=2)
                row.pack_propagate(False)
                row.grid_columnconfigure(0, minsize=260)
                row.grid_columnconfigure(1, weight=1)
                row.grid_columnconfigure(2, minsize=90)
                row.grid_columnconfigure(3, minsize=58)
                row.grid_rowconfigure(0, weight=1)
                tk.Label(
                    row, text=name, font=F["body_b"], bg=C["panel"], fg=TXT, anchor="e", padx=8, wraplength=244
                ).grid(row=0, column=0, sticky="nsew")
                bar_host = tk.Frame(row, bg=C["card"], height=20)
                bar_host.grid(row=0, column=1, sticky="ew", padx=(8, 8), pady=10)
                bar_host.grid_propagate(False)
                tk.Frame(bar_host, bg=C["warn"], height=20).place(relx=0, rely=0, relwidth=ratio, relheight=1.0)
                tk.Label(
                    row,
                    text=_fmt_usd(info["usd"]),
                    font=F["badge"],
                    bg=C["warn"],
                    fg=C["ok_fg"],
                    anchor="center",
                    padx=6,
                ).grid(row=0, column=2, sticky="ew", padx=(0, 6), pady=8)
                tk.Label(
                    row, text=_("stats_count_suffix", count=info["count"]), font=F["small"], bg=BG, fg=SUB, anchor="w"
                ).grid(row=0, column=3, sticky="w")

        # ════════════════════════════════════════════════════════
        #   ④ 标签热度 Top-10（容器 + 可重绘函数）
        # ════════════════════════════════════════════════════════
        _sec_title("🏷", _("stats_top_tags"), _("stats_top_tags_scope"))
        tf = tk.Frame(inner, bg=BG)
        tf.pack(fill="x", padx=PX, pady=(8, 36))

        def _render_tags(stats: dict):
            for w in tf.winfo_children():
                w.destroy()
            if not stats["top_tags"]:
                tk.Label(tf, text=_("stats_no_tags"), font=F["body_i"], bg=BG, fg=SUB).pack(anchor="w", pady=16)
                return
            max_tc = stats["top_tags"][0][1] or 1
            # 排名数字落在面板底色上。第 3 名与之后的名次原先用深棕/深灰，
            # 对比度只有 3.2:1 / 2.1:1，11pt 粗体字基本看不清
            RANK_COLORS = [C["gold"], "#94a3b8", "#d97706"] + [C["text_muted"]] * 10
            for rank, (tag, cnt) in enumerate(stats["top_tags"], 1):
                tc = tag_color(tag)
                row = tk.Frame(tf, bg=C["panel"], highlightbackground=BORDER, highlightthickness=1)
                row.pack(fill="x", pady=3)

                # 排名
                tk.Label(
                    row,
                    text=f"#{rank}",
                    font=F["mono_lg"],
                    bg=C["panel"],
                    fg=RANK_COLORS[rank - 1],
                    width=3,
                    anchor="e",
                    padx=6,
                    pady=8,
                ).pack(side="left")

                # 标签徽章
                badge = tk.Frame(row, bg=tc)
                badge.pack(side="left", padx=8, pady=5)
                tk.Label(badge, text=f"  {tag}  ", font=F["body_b"], bg=tc, fg="white", pady=4).pack()

                # 进度条（弹性）
                bar_host = tk.Frame(row, bg=C["card"], height=20)
                bar_host.pack(side="left", fill="x", expand=True, pady=7)
                bar_host.pack_propagate(False)
                ratio = cnt / max_tc
                tk.Frame(bar_host, bg=tc, height=20).place(relx=0, rely=0, relwidth=ratio, relheight=1.0)

                # 次数 + 百分比
                pct_v = cnt / max(sum(c for _, c in stats["top_tags"]), 1) * 100
                tk.Label(
                    row,
                    text=_("stats_count_pct", count=cnt, pct=f"{pct_v:.0f}"),
                    font=F["mono_sm"],
                    bg=C["panel"],
                    fg=SUB,
                    width=11,
                    anchor="w",
                ).pack(side="left", padx=8)

        # ── 后台加载：大历史量下 get_stats / streak / heatmap 会扫描全表，
        #    主线程只负责渲染；generation 计数丢弃过期结果（刷新/切年竞态）。
        _stats_gen = [0]
        # 同一时刻只跑一轮查询：连点刷新/快速切年时只保留最后一个请求，
        # 等当前这轮结束再跑，避免多轮全表扫描叠加
        _load_lock = threading.Lock()
        _load_state = {"busy": False, "queued": None}

        def _set_streak(streak: int):
            daily_sub_lbl.config(text=_("stats_streak", n=streak) if streak >= 2 else "")

        def _apply_stats(bundle: dict, year: int, full: bool):
            if full:
                stats = bundle["stats"]
                _render_summary(stats)
                _render_daily(stats)
                _render_providers(stats)
                _render_tags(stats)
                _render_cost(bundle["cost"])
                _build_year_buttons(bundle["years"])
                _set_streak(bundle["streak"])
                self._upd_lbl.config(text=_("stats_updated_at", time=datetime.now().strftime("%H:%M:%S")))
            _draw_heatmap(year, bundle["heatmap"], bundle["year_stats"])

        def _load_stats(full: bool = True, year: int | None = None):
            target_year = _sel_year[0] if year is None else year
            with _load_lock:
                _stats_gen[0] += 1
                if _load_state["busy"]:
                    _load_state["queued"] = (full, target_year)
                    return
                _load_state["busy"] = True
            gen = _stats_gen[0]

            def _query():
                bundle = {
                    "heatmap": get_year_heatmap(target_year),
                    "year_stats": get_year_stats(target_year),
                }
                if full:
                    bundle.update(
                        stats=get_stats(),
                        streak=get_generation_streak(),
                        years=get_available_years(),
                        cost=estimate_history_cost(),
                    )
                return bundle

            def _run():
                try:
                    bundle = _query()
                except Exception as exc:
                    err_text = str(exc)[:120]  # except 块结束后 exc 会被删除

                    def _fail():
                        if gen != _stats_gen[0]:
                            return
                        try:
                            if not win.winfo_exists():
                                return
                        except tk.TclError:
                            return
                        # 刷新/首次加载失败都要有回执，不能静默无反应
                        self.app._toast(_("stats_refresh_failed", err=err_text), "error")

                    try:
                        win.after(0, _fail)
                    except (tk.TclError, RuntimeError):
                        # 窗口已销毁 / 解释器不在 mainloop（测试收尾）时丢弃回执
                        pass
                    return

                def _apply():
                    if gen != _stats_gen[0]:
                        return  # 已有更新的加载请求，本次结果作废
                    try:
                        if not win.winfo_exists():
                            return
                    except tk.TclError:
                        return
                    _apply_stats(bundle, target_year, full)

                try:
                    win.after(0, _apply)
                except (tk.TclError, RuntimeError):
                    pass

            def _worker():
                try:
                    _run()
                finally:
                    with _load_lock:
                        _load_state["busy"] = False
                        queued = _load_state["queued"]
                        _load_state["queued"] = None
                    if queued is not None:
                        _load_stats(full=queued[0], year=queued[1])

            threading.Thread(target=_worker, daemon=True, name="stats-load").start()

        # ── 就地刷新：后台重读数据重绘全部动态区，窗口/滚动位置/年份选择保留 ──
        def _refresh_all():
            _load_stats(full=True)

        _load_stats(full=True)

    # ── 单例代理：App._show_stats 以窗口语义管理本实例 ─────────
    def winfo_exists(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def lift(self):
        self.win.lift()

    def focus_force(self):
        self.win.focus_force()

    # ── 导出 ────────────────────────────────────────────────
    def _export_common(self, ext: str, filetypes: list):
        """保存对话框公共路径解析；用户取消返回 None。"""
        from tkinter import filedialog

        return filedialog.asksaveasfilename(
            title=_("stats_export_csv" if ext == "csv" else "stats_export_image"),
            defaultextension=ext,
            initialfile=f"2image-stats-{datetime.now().strftime('%Y-%m-%d')}{ext}",
            filetypes=filetypes,
            parent=self.win,
        )

    def _ui(self, callback) -> None:
        """Run ``callback`` on the UI thread; dropped when the window or the interpreter is gone."""
        try:
            self.win.after(0, callback)
        except (tk.TclError, RuntimeError):
            pass

    def _export_in_background(self, path: str, build) -> None:
        """Export on a worker thread: a large history scans the whole table and must not freeze the UI."""
        state = {}

        def _worker():
            try:
                state["result"] = build()
            except Exception as exc:
                self._ui(lambda exc=exc: self._export_failed(exc))
                return
            self._ui(lambda: self._export_done(path, state["result"]))

        threading.Thread(target=_worker, daemon=True, name="stats-export").start()

    def _export_failed(self, exc: Exception) -> None:
        if self.winfo_exists():
            self.app._toast(_("stats_export_failed", err=str(exc)[:200]), "error")

    def _export_done(self, path: str, result) -> None:
        if not self.winfo_exists():
            return
        self.app._toast(_("stats_export_done", name=os.path.basename(path)), "success")
        if isinstance(result, int):  # CSV 导出返回写入的行数
            self.app._log(f"📊 统计导出 CSV: {result} 行 → {path}")
        else:
            self.app._log(f"📊 统计分享图: {path}")

    def _export_csv(self):
        from services.stats_export import build_stats_csv

        path = self._export_common(".csv", [("CSV", "*.csv")])
        if path:
            self._export_in_background(path, lambda: build_stats_csv(path))

    def _export_share_image(self):
        from services.stats_export import render_share_image

        path = self._export_common(".png", [("PNG", "*.png")])
        if path:
            self._export_in_background(path, lambda: render_share_image(path))
