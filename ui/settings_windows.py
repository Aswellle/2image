"""
ui/settings_windows.py — 设置/快捷键弹窗
──────────────────────────────────────────
从 services/application/settings_controller.py 迁入：services 层
不应反向 import tkinter 构建 UI（四层依赖 ui → services 单向），
controller 只保留方法签名并委托到这里。窗口几何走 config.ui_geometry
按系统缩放系数放大（与 v2.10.0 其余弹窗一致）。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from config.fonts import F
from config.theme import DARK_THEME as C
from config.i18n import _
from config.ui_geometry import centered_geometry, scaled
from config.settings import SIZE_OPTIONS, parse_size, save_config


class ShortcutsWindow(tk.Toplevel):
    """键盘快捷键速查表。"""

    def __init__(self, parent_app):
        super().__init__(parent_app.root)
        self.app = parent_app
        self.root = parent_app.root
        win = self
        win.title("⌨ " + _("settings_shortcuts_title"))
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(parent_app.root)  # 模态归属主窗
        win.grab_set()
        win.update_idletasks()
        w, h = fit_win(self, 520, 620)
        win.geometry(centered_geometry(parent_app.root, w, h))
        win.bind("<Escape>", lambda _e: win.destroy())

        hdr = tk.Frame(win, bg=C["acc"])
        hdr.pack(fill="x")
        tk.Label(hdr, text="⌨  " + _("settings_shortcuts_title"), font=F["h1"], bg=C["acc"], fg="white").pack(
            side="left", padx=16, pady=10
        )

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=20, pady=16)

        rows = [
            (_("shortcut_generate"), "Ctrl + Enter  /  Ctrl + R"),
            (_("shortcut_wizard"), "Ctrl + P"),
            (_("shortcut_phrase"), "Ctrl + B"),
            (_("shortcut_save_as"), "Ctrl + S"),
            (_("shortcut_export_history"), "Ctrl + E"),
            (_("shortcut_open_viewer"), "Ctrl + O"),
            (_("shortcut_clear_log"), "Ctrl + L"),
            (_("shortcut_queue_tab"), "Ctrl + Q"),
            (_("shortcut_variants_tab"), "Ctrl + 2"),
            (_("shortcut_toggle_sidebar"), "Ctrl + \\"),
            (_("shortcut_delete_entry"), "Delete"),
            (_("shortcut_history_nav"), "← / → / ↑ / ↓ / Home / End"),
            (_("shortcut_close_overlay"), "Esc"),
        ]
        for i, (action, keys) in enumerate(rows):
            rb = C["panel"] if i % 2 == 0 else C["bg"]
            row = tk.Frame(body, bg=rb)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=action, font=F["input"], bg=rb, fg=C["text"], width=20, anchor="w").pack(
                side="left", padx=(10, 0), pady=6
            )
            tk.Label(row, text=keys, font=F["mono_lg"], bg=rb, fg=C["ok"], anchor="w").pack(
                side="left", padx=12, pady=6
            )

        close_btn = tk.Button(
            win,
            text=_("btn_close"),
            font=F["input"],
            bg=C["acc"],
            fg="white",
            bd=0,
            padx=24,
            pady=6,
            cursor="hand2",
            command=win.destroy,
        )
        # 底部操作优先分配空间：pack 顺序决定裁切优先级，窗口被压小时
        # 最后 pack 的控件先被裁掉——关闭按钮不能成为那个控件
        close_btn.pack(side="bottom", pady=(8, 16), before=body)


class AppSettingsWindow(tk.Toplevel):
    """应用偏好设置（语言 / 默认尺寸 / 启动行为）。"""

    # 默认尺寸下拉的初始值：下拉之外的自定义尺寸（手改配置）照常沿用，
    # 解析不出像素时回落 1024x1024
    def _initial_size(self) -> str:
        value = str(self.app.cfg.get("default_size") or "").replace("×", "x")
        return value if parse_size(value) else SIZE_OPTIONS[2]

    def __init__(self, parent_app):
        super().__init__(parent_app.root)
        self.app = parent_app
        self.root = parent_app.root
        win = self
        win.title("🖼 " + _("settings_prefs_title"))
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(parent_app.root)  # 模态归属主窗
        win.grab_set()
        win.update_idletasks()
        w, h = fit_win(self, 460, 440)
        win.geometry(centered_geometry(parent_app.root, w, h))
        win.bind("<Escape>", lambda _e: win.destroy())

        hdr = tk.Frame(win, bg=C["acc"])
        hdr.pack(fill="x")
        tk.Label(hdr, text="🖼  " + _("settings_prefs_title"), font=F["h1"], bg=C["acc"], fg="white").pack(
            side="left", padx=16, pady=10
        )

        body = tk.Frame(win, bg=C["bg"])
        body.pack(fill="both", expand=True, padx=24, pady=16)

        tk.Label(body, text=_("settings_language"), font=F["btn"], bg=C["bg"], fg=C["sub"]).pack(
            anchor="w", pady=(0, 4)
        )
        lang_var = tk.StringVar(value=self.app.cfg.get("language", "zh-CN"))
        lang_frame = tk.Frame(body, bg=C["bg"])
        lang_frame.pack(fill="x", pady=(0, 14))
        for code, native in self.app.SUPPORTED_LANGUAGES.items():
            tk.Radiobutton(
                lang_frame,
                text=native,
                variable=lang_var,
                value=code,
                font=F["body"],
                bg=C["bg"],
                fg=C["text"],
                activebackground=C["bg"],
                selectcolor=C["entry"],
            ).pack(side="left", padx=(0, 14))

        tk.Label(body, text=_("settings_default_size"), font=F["btn"], bg=C["bg"], fg=C["sub"]).pack(
            anchor="w", pady=(0, 4)
        )
        sz_var = tk.StringVar(value=self._initial_size())
        ttk.Combobox(body, textvariable=sz_var, state="readonly", width=20, values=list(SIZE_OPTIONS)).pack(
            anchor="w", pady=(0, 14)
        )

        tk.Label(body, text=_("settings_startup"), font=F["btn"], bg=C["bg"], fg=C["sub"]).pack(anchor="w", pady=(0, 4))
        wiz_var = tk.BooleanVar(value=self.app.cfg.get("show_wizard_on_start", True))
        tk.Checkbutton(
            body,
            text=_("settings_show_wizard"),
            variable=wiz_var,
            font=F["body"],
            bg=C["bg"],
            fg=C["text"],
            activebackground=C["bg"],
            selectcolor=C["entry"],
        ).pack(anchor="w")
        upd_var = tk.BooleanVar(value=self.app.cfg.get("update_check_on_start", True))
        tk.Checkbutton(
            body,
            text=_("settings_update_on_start"),
            variable=upd_var,
            font=F["body"],
            bg=C["bg"],
            fg=C["text"],
            activebackground=C["bg"],
            selectcolor=C["entry"],
        ).pack(anchor="w")

        st = tk.Label(body, text="", font=F["body"], bg=C["bg"], fg=C["ok"])
        st.pack(anchor="w", pady=(12, 0))

        def _save() -> None:
            # 先落盘再改内存：写盘失败时内存配置保持原样，不会出现
            # 「界面显示已保存、重启后却丢失」的不一致
            updates = {
                "default_size": sz_var.get(),
                "show_wizard_on_start": wiz_var.get(),
                "update_check_on_start": upd_var.get(),
            }
            try:
                save_config({**self.app.cfg, **updates})
            except OSError as exc:
                messagebox.showerror(_("dlg_tip"), _("wizard_save_failed", err=str(exc)), parent=win)
                return
            self.app.cfg.update(updates)
            self.app.content.szv.set(sz_var.get())
            if lang_var.get() != self.app.cfg.get("language", "zh-CN"):
                # set_language 内部会再次 save_config 并提示重启生效
                self.app.settings_controller.set_language(lang_var.get())
                st.config(text=_("settings_lang_restart"))
                win.after(2500, win.destroy)
                return
            st.config(text=_("settings_saved"))
            win.after(1200, win.destroy)

        bot = tk.Frame(win, bg=C["panel"])
        # 保存/取消优先分配空间：先于可扩展 body 入 pack 队列，
        # 小屏或高缩放下不会被 body 挤到窗口之外
        bot.pack(fill="x", side="bottom", before=body)
        tk.Button(
            bot,
            text=_("btn_save"),
            font=F["btn"],
            bg=C["ok"],
            fg=C["ok_fg"],  # ok 绿底上的深色文字（原裸色值改令牌）
            bd=0,
            padx=24,
            pady=8,
            cursor="hand2",
            command=_save,
        ).pack(side="right", padx=16, pady=10)
        tk.Button(
            bot,
            text=_("btn_cancel"),
            font=F["body"],
            bg=C["panel"],
            fg=C["sub"],
            bd=0,
            padx=16,
            pady=8,
            cursor="hand2",
            command=win.destroy,
        ).pack(side="right", pady=10)


def fit_win(win: tk.Toplevel, base_w: int, base_h: int) -> tuple[int, int]:
    """96dpi 基准几何 → 缩放并钳制工作区（对齐其他弹窗的做法）。"""
    from config.ui_geometry import fit_to_workarea

    return fit_to_workarea(win, scaled(win, base_w), scaled(win, base_h))
