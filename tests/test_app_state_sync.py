"""tests/test_app_state_sync.py — 主窗口「当前图片」状态与界面一致性回归。

真实构造 App（内存库 + mock 配置读写），覆盖：
  · 生成成功后进度条保持占位，不随成功被撤下
  · 取消生效前已完成的结果如实提示，而不是显示成一次正常成功
  · 调试日志面板行数有上限
  · 尺寸下拉与配置共用同一份选项表
  · 选取/清除参考图时，「当前图片」状态与预览保持一致
"""

from __future__ import annotations

import io
import tkinter as tk
import tkinter.ttk as ttk
from PIL import Image

from config.i18n import _
from config.settings import SIZE_OPTIONS

_buf = io.BytesIO()
Image.new("RGB", (2, 2), "red").save(_buf, format="PNG")
PNG_BYTES = _buf.getvalue()


def _log_line_count(a) -> int:
    return int(a.content.logt.index("end-1c").split(".")[0])


def _descendants(widget):
    todo = [widget]
    while todo:
        w = todo.pop()
        for child in w.winfo_children():
            todo.append(child)
            yield child


# ── 生成成功收尾 ──────────────────────────────────────────────


def test_success_keeps_progress_bar_in_place(app):
    """进度条常驻占位：成功后只停动画，不能 pack_forget 把布局顶上去。"""
    a, _saved = app
    assert a.content.pb.winfo_manager() == "pack"
    a._ok(PNG_BYTES, "x.png", "P")
    assert a.content.pb.winfo_manager() == "pack"
    assert a.cur_path == "x.png"
    assert a._cur_bytes == PNG_BYTES
    assert a.content.gb.cget("text") == _("btn_generate")


def test_success_after_cancel_is_reported_honestly(app, monkeypatch):
    a, _saved = app
    shown: list = []
    monkeypatch.setattr(a, "_st", lambda msg, k="ok": shown.append((msg, k)))

    a._ok(PNG_BYTES, "x.png", "P", after_cancel=True)
    assert shown[0] == (_("status_success_after_cancel", prov="P"), "warn")

    a._ok(PNG_BYTES, "y.png", "P")
    assert shown[1] == (_("status_success", prov="P"), "ok")


# ── 调试日志面板 ──────────────────────────────────────────────


def test_log_panel_trims_oldest_lines(app, monkeypatch, tk_root):
    a, _saved = app
    monkeypatch.setattr(a, "_LOG_MAX_LINES", 10)
    monkeypatch.setattr(a, "_LOG_KEEP_LINES", 6)
    baseline = _log_line_count(a)

    for i in range(12):
        a._log(f"line {i}")
    tk_root.update()

    assert a._log_lines == 7  # 第 11 条触发裁剪到 6 条，第 12 条追加
    assert _log_line_count(a) == baseline + 7
    body = a.content.logt.get("1.0", "end")
    assert "line 11" in body
    assert "line 0" not in body  # 最旧的已被裁掉


def test_clear_log_resets_line_counter(app, monkeypatch, tk_root):
    a, _saved = app
    monkeypatch.setattr(a, "_LOG_MAX_LINES", 4)
    monkeypatch.setattr(a, "_LOG_KEEP_LINES", 2)

    for i in range(6):
        a._log(f"line {i}")
    tk_root.update()
    assert a._log_lines == 3

    a._clr_log()
    assert a._log_lines == 0
    a._log("after clear")
    tk_root.update()
    assert _log_line_count(a) == 2  # 一行日志 + Text 固有的末尾空行
    assert a._log_lines == 1


# ── 尺寸下拉 ──────────────────────────────────────────────────


def test_size_dropdown_lists_every_shared_option(app):
    a, _saved = app
    combo = next(
        w
        for w in _descendants(a.root)
        if isinstance(w, ttk.Combobox) and str(w.cget("textvariable")) == str(a.content.szv)
    )
    assert list(combo.cget("values")) == list(SIZE_OPTIONS)
    assert a.content.szv.get() in SIZE_OPTIONS


def test_main_window_shows_a_custom_default_size(tk_root, monkeypatch):
    """配置里的默认尺寸不在下拉选项里（用户手改）时照常显示，不换成下拉里的选项。"""
    import data.repository as repo
    import ui.app as app_mod

    from config.fonts import init_fonts
    from config.settings import DEFAULT_CONFIG

    repo._set_test_db(":memory:")
    repo.init_db()
    init_fonts()
    cfg = dict(DEFAULT_CONFIG, default_size="1536x1024", show_wizard_on_start=False)
    monkeypatch.setattr(app_mod, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(app_mod, "save_config", lambda _cfg: None)
    top = tk.Toplevel(tk_root)
    top.withdraw()
    try:
        a = app_mod.App(top)
        assert a.content.szv.get() == "1536x1024"
    finally:
        top.destroy()


# ── 参考图与「当前图片」状态 ──────────────────────────────────


def _pick_ref(a, monkeypatch, ref_path):
    monkeypatch.setattr("tkinter.filedialog.askopenfilename", lambda **kwargs: str(ref_path))
    a.content._pick_ref_image()


def test_picking_reference_image_syncs_current_image_state(app, monkeypatch, tmp_path):
    a, _saved = app
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)

    _pick_ref(a, monkeypatch, ref)

    assert a.content._ref_image == PNG_BYTES
    # 另存为 / 复制路径 / 查看器跟随预览里的这张图，而不是之前选中的历史图
    assert a.cur_path == str(ref)
    assert a._cur_bytes == PNG_BYTES


def test_clearing_reference_image_clears_stale_current_image(app, monkeypatch, tmp_path):
    a, _saved = app
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    _pick_ref(a, monkeypatch, ref)
    assert a.cur_path == str(ref)

    a.content._clear_ref_image()

    assert a.content._ref_image is None
    assert a.cur_path is None  # 预览里已经没有这张图了
    assert a._cur_bytes is None


def test_clearing_reference_keeps_unrelated_current_image(app):
    """当前图片已被新生成的结果替换时，清除参考图不能把它一并清掉。"""
    a, _saved = app
    a.content._ref_path = "C:/old/ref.png"
    a.cur_path = "C:/new/generated.png"
    a._cur_bytes = b"generated"

    a.content._clear_ref_image()

    assert a.cur_path == "C:/new/generated.png"
    assert a._cur_bytes == b"generated"
