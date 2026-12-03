#!/usr/bin/env python3
"""
main.py — 程序入口
───────────────────
职责：DPI 感知初始化 → 数据库初始化 → 启动 Tkinter 主窗口。
不包含任何业务逻辑，保持入口文件极简。
"""

import tkinter as tk
import sys
import os

from services.logger import flush_logs, log_to_file

_APP_USER_MODEL_ID = "Aswellle.2image"
_ICON_FILE = "ICON_256x256.ico"

# 将项目根目录加入 Python 路径，确保包导入正常
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _resource_path(filename: str) -> str:
    return os.path.join(
        getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
        filename,
    )


def _set_windows_app_user_model_id():
    if sys.platform == "win32":
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID(_APP_USER_MODEL_ID)


def _configure_window_icon(root: tk.Tk):
    root.iconbitmap(_resource_path(_ICON_FILE))


def _enable_dpi_awareness():
    """Windows 下启用 DPI 感知，避免界面模糊。"""
    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def main():
    _set_windows_app_user_model_id()
    _enable_dpi_awareness()

    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 40_000_000  # decompression-bomb guard (~40 Mpx)

    # ── 字体初始化（加载缓存字体，后台下载缺失字体）────────────
    from config.fonts import init_fonts

    init_fonts()

    # ── 数据目录迁移（旧版 ~/.text_to_image_app → 新版 ~/2image）──
    from config.settings import migrate_legacy_data

    if migrate_legacy_data():
        log_to_file("[迁移] 旧版数据已成功迁移到 ~/2image 目录")

    # ── 数据库初始化（建表 / 迁移旧 JSON）──────────────────────
    from data.repository import init_db, migrate_from_json
    from config.settings import APP_DIR

    init_db()
    old_json = os.path.join(APP_DIR, "history.json")
    migration = migrate_from_json(old_json)
    # migrate_from_json 返回统计 dict；旧代码把它当整数判断/格式化，
    # 导致每次启动都记录一条 “{'migrated': 0, ...} 条记录” 的假日志。
    if migration.get("migrated"):
        log_to_file(f"[迁移] 已从 history.json 导入 {migration['migrated']} 条记录到 SQLite")

    # ── 启动 UI ─────────────────────────────────────────────────
    from ui.app import App

    root = tk.Tk()
    root.withdraw()
    _configure_window_icon(root)
    App(root)
    root.deiconify()

    # ── 更新确认（独立更新器等待的完成标记，见 services/updater/state.py）──
    def _confirm_pending_update():
        try:
            from services.updater import state as upd_state
            from services.updater.version import get_current_version

            upd_state.purge_runtime_dirs()
            if upd_state.confirm_pending_update(get_current_version()):
                log_to_file(f"[更新] 新版本 v{get_current_version()} 运行正常，已写入完成标记")
        except Exception as exc:
            log_to_file(f"[更新] 确认标记处理失败: {type(exc).__name__}")

    root.after(1200, _confirm_pending_update)
    root.mainloop()
    # 更新器接管/正常退出后，确保异步日志队列已落盘
    flush_logs(1.0)


if __name__ == "__main__":
    main()
