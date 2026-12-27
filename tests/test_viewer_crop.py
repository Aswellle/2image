"""tests/test_viewer_crop.py — 查看器的裁剪换算、元数据保留与加载容错。

· 放大倍率被像素预算压缩时，裁剪按画布上实际显示的帧换算回原图
· 覆盖保存 / 另存为保留 PNG 里的提示词、Seed、接口等元数据
· 打不开的图片给出提示，而不是在回调里抛异常
"""

from __future__ import annotations

import io
import os
import time
from unittest.mock import Mock

import pytest
from PIL import Image, PngImagePlugin

from config.i18n import _

SRC_W, SRC_H = 40, 20


def _png(w: int, h: int, **texts) -> bytes:
    buf = io.BytesIO()
    meta = PngImagePlugin.PngInfo()
    for key, value in texts.items():
        meta.add_text(key, value)
    Image.new("RGB", (w, h), (200, 30, 30)).save(buf, "PNG", pnginfo=meta)
    return buf.getvalue()


def _pump(tk_root, done, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tk_root.update()
        if done():
            return True
        time.sleep(0.01)
    tk_root.update()
    return bool(done())


def _ready(win) -> bool:
    # 渲染线程在飞或防抖定时器未触发时都算未就绪
    return win._photo is not None and win._pending_job is None and win._render_timer is None


# ── 裁剪换算 ──────────────────────────────────────────────────


def test_crop_uses_the_displayed_frame_when_zoom_is_clamped(app, tk_root, monkeypatch):
    """显示帧被像素预算压缩到 28×14（名义上是 80×40）：选中整张可见图
    必须对应整张原图，而不是原图中间的一小块。"""
    from ui import viewer as viewer_mod

    monkeypatch.setattr(viewer_mod, "_MAX_RENDER_PIXELS", 400)
    a, _saved = app
    win = viewer_mod.ImageViewerWindow(a)
    try:
        win.load_bytes(_png(SRC_W, SRC_H), "")
        assert _pump(tk_root, lambda: _ready(win)), "fit 渲染未完成"

        win._zoom = 2.0  # 名义 80×40 = 3200 像素 > 预算 400
        win._do_zoom()
        assert _pump(tk_root, lambda: _ready(win) and win._photo.width() == 28)
        assert (win._photo.width(), win._photo.height()) == (28, 14)

        # 换算出错时旧实现会弹「裁剪区域过小」的模态框：这里一并拦下
        monkeypatch.setattr(viewer_mod.messagebox, "showwarning", Mock())
        cx, cy = win._img_cx, win._img_cy
        win._crop_coords = (cx - 14, cy - 7, cx + 14, cy + 7)
        preview = Mock()
        monkeypatch.setattr(win, "_crop_preview", preview)

        win._crop_confirm()

        preview.assert_called_once_with(0, 0, SRC_W, SRC_H)
    finally:
        win._on_close()


def test_crop_maps_canvas_quad_to_original_pixels(app, tk_root, monkeypatch):
    """未被压缩的常规缩放下，选中左上角四分之一对应原图左上角四分之一。"""
    from ui import viewer as viewer_mod

    a, _saved = app
    win = viewer_mod.ImageViewerWindow(a)
    try:
        win.load_bytes(_png(SRC_W, SRC_H), "")
        assert _pump(tk_root, lambda: _ready(win))

        win._zoom = 1.0
        win._do_zoom()
        assert _pump(tk_root, lambda: _ready(win) and win._photo.width() == SRC_W)

        cx, cy = win._img_cx, win._img_cy
        win._crop_coords = (cx - SRC_W // 2, cy - SRC_H // 2, cx, cy)  # 左上四分之一
        preview = Mock()
        win._crop_preview = preview
        monkeypatch.setattr(viewer_mod.messagebox, "showwarning", Mock())

        win._crop_confirm()

        assert preview.call_args.args[0] in (0, 1) and preview.call_args.args[1] in (0, 1)
        assert preview.call_args.args[2:] == (SRC_W // 2, SRC_H // 2)
    finally:
        win._on_close()


# ── 元数据 ────────────────────────────────────────────────────


def test_overwrite_save_keeps_generation_metadata(tmp_path):
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "image.png"
    src = _png(16, 16, Prompt="a cat on a sofa", Seed="12345", Provider="SiliconFlow", Translated="a cat")
    dest.write_bytes(src)
    with Image.open(io.BytesIO(src)) as opened:
        img = opened.convert("RGBA")

    ImageViewerWindow._save_to_path(img, str(dest))

    with Image.open(dest) as saved:
        assert saved.info["Prompt"] == "a cat on a sofa"
        assert saved.info["Seed"] == "12345"
        assert saved.info["Provider"] == "SiliconFlow"
        assert saved.info["Translated"] == "a cat"
        assert saved.size == (16, 16)


def test_overwrite_save_retries_while_the_target_is_briefly_locked(tmp_path, monkeypatch):
    """覆盖保存：目标文件被杀毒软件 / 索引器短暂占用而报「拒绝访问」时重试，不直接失败。

    全量测试里实际发生过：目标文件刚写出就被别的进程扫到，os.replace 报 WinError 5。
    """
    import config.settings as settings
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "image.png"
    src = _png(16, 16, Prompt="a cat on a sofa")
    dest.write_bytes(src)
    with Image.open(io.BytesIO(src)) as opened:
        img = opened.convert("RGBA")

    attempts: list = []
    real_replace = os.replace
    target = os.path.normcase(os.path.abspath(str(dest)))

    def _flaky_replace(src_path, dst_path):
        # os.replace 是进程级的：全量运行时别的线程可能正好在替换别的文件，
        # 那些调用与本用例无关，照常放行、不计数
        if os.path.normcase(os.path.abspath(dst_path)) != target:
            return real_replace(src_path, dst_path)
        attempts.append(1)
        if len(attempts) <= 2:
            raise PermissionError(13, "Access is denied")
        return real_replace(src_path, dst_path)

    monkeypatch.setattr(settings.os, "replace", _flaky_replace)
    monkeypatch.setattr(settings.time, "sleep", lambda seconds: None)

    ImageViewerWindow._save_to_path(img, str(dest))

    assert len(attempts) == 3
    with Image.open(dest) as saved:
        assert saved.info["Prompt"] == "a cat on a sofa"
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_overwrite_save_gives_up_after_bounded_retries_and_keeps_the_original(tmp_path, monkeypatch):
    """目标文件一直被占用：重试到上限后照常报错，原文件原样保留，临时文件已清理。"""
    import config.settings as settings
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "image.png"
    src = _png(16, 16, Prompt="a cat on a sofa")
    dest.write_bytes(src)
    with Image.open(io.BytesIO(src)) as opened:
        img = opened.convert("RGBA")

    attempts: list = []
    real_replace = os.replace
    target = os.path.normcase(os.path.abspath(str(dest)))

    def _always_denied(src_path, dst_path):
        # 与上一条用例同理：只拦截目标文件，别的线程替换别的文件照常放行
        if os.path.normcase(os.path.abspath(dst_path)) != target:
            return real_replace(src_path, dst_path)
        attempts.append(1)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(settings.os, "replace", _always_denied)
    monkeypatch.setattr(settings.time, "sleep", lambda seconds: None)

    with pytest.raises(PermissionError):
        ImageViewerWindow._save_to_path(img, str(dest))

    assert len(attempts) == settings._REPLACE_ATTEMPTS
    assert dest.read_bytes() == src
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_cropped_save_keeps_the_prompt_of_the_source(tmp_path):
    from ui.viewer import ImageViewerWindow

    with Image.open(io.BytesIO(_png(16, 16, Prompt="wide scene", Seed="7"))) as opened:
        cropped = opened.convert("RGBA").crop((0, 0, 8, 8))

    ImageViewerWindow._save_to_path(cropped, str(tmp_path / "crop.png"))

    with Image.open(tmp_path / "crop.png") as saved:
        assert saved.size == (8, 8)
        assert saved.info.get("Prompt") == "wide scene" and saved.info.get("Seed") == "7"


def test_save_without_metadata_writes_a_plain_png(tmp_path):
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "plain.png"
    ImageViewerWindow._save_to_path(Image.new("RGB", (4, 4)), str(dest))
    with Image.open(dest) as saved:
        assert saved.format == "PNG" and saved.size == (4, 4)


# ── 加载容错 ──────────────────────────────────────────────────


def test_unreadable_image_is_reported_not_raised(app, monkeypatch):
    from ui import viewer as viewer_mod

    a, _saved = app
    win = viewer_mod.ImageViewerWindow(a)
    try:
        shown = Mock()
        monkeypatch.setattr(viewer_mod.messagebox, "showerror", shown)

        win.load_bytes(b"this is not an image at all", "broken.png")
        assert win._img_orig is None and win._pending_load is None
        shown.assert_called_once()
        assert shown.call_args.args[1].startswith(_("viewer_load_failed", err=""))  # 带上具体原因

        truncated = _png(16, 16)[:40]  # 头部合法、数据被截断
        win.load_bytes(truncated, "cut.png")
        assert win._img_orig is None
        assert shown.call_count == 2
    finally:
        win._on_close()


def test_valid_image_still_loads(app, tk_root):
    from ui import viewer as viewer_mod

    a, _saved = app
    win = viewer_mod.ImageViewerWindow(a)
    try:
        win.load_bytes(_png(SRC_W, SRC_H, Provider="P"), "x.png")
        assert win._img_orig is not None and win._img_orig.size == (SRC_W, SRC_H)
        assert win._cur_path == "x.png"
        assert _pump(tk_root, lambda: _ready(win))
        assert win._shown_scale is not None
    finally:
        win._on_close()
