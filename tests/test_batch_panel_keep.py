"""tests/test_batch_panel_keep.py — 变体面板的保留 / 清理 / 取消回归。

真实构造 App（内存库 + mock 配置读写），覆盖：
  · 保留失败（写库异常）时格子保持「完成」态并可重试，不再假成功
  · 保留成功后的界面回调异常不会被当成保留失败
  · 新批次 / 重置会清掉「已生成但未保留」的变体文件，已保留的不动
  · 错峰等待可被「停止」立即打断
  · 批次被重置后，晚到的结果文件不会变成孤儿
  · 出错格子显示本地化原因而不是异常类名
"""

from __future__ import annotations

import io
import os
import sqlite3
import threading
import time

import pytest
from PIL import Image

from config.i18n import _
from data.repository import get_all_entries
from services.generation.cancellation import CancellationToken
from services.generation.errors import ProviderAuthError, ProviderConfigError, ProviderError

_buf = io.BytesIO()
Image.new("RGB", (4, 4), "blue").save(_buf, format="PNG")
PNG_BYTES = _buf.getvalue()


@pytest.fixture(autouse=True)
def _no_recycle_bin(monkeypatch):
    """测试文件的删除走直接 unlink，不往用户回收站里塞临时文件。"""
    from data import file_ownership

    monkeypatch.setattr(file_ownership, "_send_to_recycle_bin", lambda path: False)


@pytest.fixture
def batch(app, tmp_path, monkeypatch):
    a, _saved = app
    from data import file_ownership

    images = tmp_path / "images"
    images.mkdir(exist_ok=True)
    monkeypatch.setattr(file_ownership, "IMAGES_DIR", str(images))
    bp = a.content._batch_panel
    bp._params = {"prompt": "a cat", "translated": "", "w": 512, "h": 512, "porder": ["p"], "cfg": {}}
    # 测试不在 mainloop 里：工作线程直接调 Tk 的 after 会抛
    # 「main thread is not in main loop」，改为入队、由测试在主线程执行
    after = _FakeAfter()
    monkeypatch.setattr(bp, "after", after)
    yield bp, images, a
    bp._batch_gen += 1  # 让可能残留的后台回调全部作废
    bp._running = False


def _write_image(images, name: str) -> str:
    path = images / name
    path.write_bytes(PNG_BYTES)
    return str(path)


def _done_cell(bp, images, idx: int, name: str):
    cell = bp._cells[idx]
    path = _write_image(images, name)
    cell.set_done(PNG_BYTES, path, "Provider X")
    return cell, path


def _start(bp, n, generate_fn, save_fn=lambda *a, **k: "x.png"):
    bp.start_batch(
        n=n,
        params=bp._params,
        translate_fn=lambda *a, **k: "a cat",
        generate_fn=generate_fn,
        save_fn=save_fn,
        log_fn=lambda m: None,
        on_keep_fn=None,
    )


class _FakeAfter:
    def __init__(self):
        self.queue: list = []

    def __call__(self, _ms, fn=None, *args):
        if fn is not None:
            self.queue.append((fn, args))
        return "fake-after"

    def run_all(self):
        while self.queue:
            fn, args = self.queue.pop(0)
            fn(*args)


def _pump(bp, done, timeout: float = 5.0) -> bool:
    """驱动工作线程排入的回调直到条件满足。"""
    after = bp.after
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        after.run_all()
        if done():
            return True
        time.sleep(0.01)
    after.run_all()
    return bool(done())


def _wait_until(done, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done():
            return True
        time.sleep(0.01)
    return bool(done())


def _wait_idle(bp, timeout: float = 5.0) -> bool:
    return _pump(bp, lambda: bp._running is False, timeout)


# ── 保留 ──────────────────────────────────────────────────────


def test_keep_writes_history_and_marks_cell(batch):
    bp, images, a = batch
    cell, path = _done_cell(bp, images, 0, "a.png")
    kept = []
    bp._on_keep = kept.append

    cell.keep_btn.invoke()

    assert cell.state == "kept"
    entries = get_all_entries()
    assert len(entries) == 1 and entries[0]["image_path"] == path
    assert kept and kept[0]["id"] == entries[0]["id"]
    assert os.path.exists(path)


def test_keep_db_failure_keeps_cell_retryable_and_reports(batch, monkeypatch):
    """写库失败不能显示成「已保留」：历史上没有这条记录，用户也无从重试。"""
    bp, images, a = batch
    cell, _path = _done_cell(bp, images, 0, "b.png")
    toasts: list = []
    monkeypatch.setattr(a, "_toast", lambda msg, level="info": toasts.append((msg, level)))
    import data.repository as repo

    real_add = repo.add_entry

    def _locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repo, "add_entry", _locked)

    cell.keep_btn.invoke()

    assert get_all_entries() == []
    assert cell.state == "done"
    assert str(cell.keep_btn.cget("state")) == "normal"
    assert toasts == [(_("batch_keep_failed", cell=1, reason=_("batch_keep_failed_db")), "error")]

    monkeypatch.setattr(repo, "add_entry", real_add)
    cell.keep_btn.invoke()  # 可以重试
    assert cell.state == "kept"
    assert len(get_all_entries()) == 1


def test_keep_without_image_data_reports_failure(batch):
    bp, _images, a = batch
    cell = bp._cells[0]
    cell.state = "done"
    cell.data = None
    cell.path = None
    toasts: list = []
    a._toast = lambda msg, level="info": toasts.append((msg, level))

    cell._keep()

    assert cell.state == "done"
    assert toasts == [(_("batch_keep_failed", cell=1, reason=_("batch_keep_failed_nodata")), "error")]


def test_refresh_callback_error_is_not_a_failed_keep(batch):
    """记录已经入库：回调抛错不能让格子停在「完成」态，否则重试会重复入库。"""
    bp, images, _ = batch
    cell, _path = _done_cell(bp, images, 0, "c.png")

    def _boom(entry):
        raise RuntimeError("ui refresh failed")

    bp._on_keep = _boom
    cell.keep_btn.invoke()

    assert cell.state == "kept"
    assert len(get_all_entries()) == 1


# ── 未保留变体的清理 ──────────────────────────────────────────


def test_new_batch_drops_unkept_variants_but_keeps_kept_ones(batch):
    bp, images, _ = batch
    kept_cell, kept_path = _done_cell(bp, images, 0, "kept.png")
    kept_cell._keep()
    _, loose_path = _done_cell(bp, images, 1, "loose.png")
    release = threading.Event()

    def _generate(*args, **kwargs):
        release.wait(5.0)
        return PNG_BYTES, "P"

    _start(bp, 1, _generate)
    try:
        assert _wait_until(lambda: not os.path.exists(loose_path)), "未保留的变体文件应被清理"
        assert os.path.exists(kept_path)  # 已入库记录对应的文件必须保留
        assert len(get_all_entries()) == 1
    finally:
        release.set()
        _wait_idle(bp)


def test_reset_cancels_token_and_invalidates_pending_callbacks(batch):
    bp, images, _ = batch
    _, loose_path = _done_cell(bp, images, 0, "reset-loose.png")
    token = CancellationToken()
    bp._batch_token = token
    bp._running = True
    gen_before = bp._batch_gen

    bp.reset()

    assert token.is_cancelled() is True
    assert bp._batch_gen == gen_before + 1
    assert _wait_until(lambda: not os.path.exists(loose_path))
    assert bp._running is False


# ── 错峰等待与取消 ────────────────────────────────────────────


def test_stop_interrupts_stagger_wait_immediately(batch):
    """点「停止」后还在错峰等待的格子立即变成「已取消」，不再空等数秒。"""
    bp, _images, _a = batch
    release = threading.Event()
    calls: list = []

    def _generate(prompt, w, h, seed, cfg, **kw):
        calls.append(seed)
        release.wait(2.0)
        raise ProviderAuthError("bad key")

    t0 = time.monotonic()
    _start(bp, 3, _generate)
    bp.cancel_batch()
    time.sleep(0.2)
    release.set()

    assert _wait_idle(bp, timeout=4.0), [c.state for c in bp._cells[:3]]
    assert time.monotonic() - t0 < 3.0  # 旧实现第 3 格要等满 4 秒
    assert len(calls) == 1  # 等待中的格子被打断，没有再发出请求
    assert [c.state for c in bp._cells[:3]] == ["error", "error", "error"]
    assert bp._cells[1].status_lbl.cget("text") == _("batch_status_cancelled")


def test_cell_error_shows_localized_reason(batch):
    bp, _images, _a = batch

    def _generate(prompt, w, h, seed, cfg, **kw):
        raise ProviderAuthError("invalid api key")

    _start(bp, 1, _generate)

    assert _wait_idle(bp)
    assert bp._cells[0].state == "error"
    assert bp._cells[0].status_lbl.cget("text") == _("err_api_key")[:22]


def test_result_arriving_after_reset_does_not_leave_orphan_file(batch):
    bp, images, _ = batch
    out = images / "late.png"
    saved = threading.Event()

    def _generate(prompt, w, h, seed, cfg, **kw):
        bp._batch_gen += 1  # 生成期间面板被重置/替换
        return PNG_BYTES, "P"

    def _save(*args, **kwargs):
        out.write_bytes(PNG_BYTES)
        saved.set()
        return str(out)

    _start(bp, 1, _generate, _save)

    assert saved.wait(3.0)
    assert _wait_until(lambda: not out.exists()), "批次作废后晚到的结果文件应被清理"
    assert bp._cells[0].state != "done"


# ── 缩略图渲染时机 ────────────────────────────────────────────


def test_set_done_survives_canvas_that_is_not_laid_out(batch, monkeypatch):
    """结果早于布局到达（变体页不是当前页/窗口未显示）：画布宽高只有 1。

    旧实现用 (宽-4, 高-4) 算缩略图会抛 ValueError，set_done 中断后批次
    计数不再前进，面板永远停在「生成中」并挡住单图生成。
    """
    bp, images, a = batch
    cell = bp._cells[0]
    path = _write_image(images, "early.png")
    monkeypatch.setattr(cell.canvas, "winfo_width", lambda: 1)
    monkeypatch.setattr(cell.canvas, "winfo_height", lambda: 1)

    cell.set_done(PNG_BYTES, path, "Provider X")

    assert cell.state == "done"
    assert str(cell.keep_btn.cget("state")) == "normal"
    assert cell._thumb_pending is True  # 先按默认尺寸画，等布局就绪后重画

    monkeypatch.setattr(cell.canvas, "winfo_width", lambda: 260)
    monkeypatch.setattr(cell.canvas, "winfo_height", lambda: 200)
    cell._on_canvas_configure()
    assert cell._thumb_pending is False


def test_set_done_still_enables_actions_when_thumbnail_rendering_fails(batch, monkeypatch):
    bp, images, a = batch
    cell = bp._cells[0]
    path = _write_image(images, "broken.png")
    monkeypatch.setattr(cell, "_render_thumb", lambda: (_ for _ in ()).throw(RuntimeError("render boom")))

    cell.set_done(PNG_BYTES, path, "Provider X")

    assert cell.state == "done"
    assert str(cell.keep_btn.cget("state")) == "normal"


# ── 共用的错误文案映射 ────────────────────────────────────────


def test_short_error_text_maps_codes_and_passes_through_others():
    from ui.error_text import short_error_text

    assert short_error_text(ProviderAuthError("x")) == _("err_api_key")
    assert short_error_text(ProviderConfigError("请先在向导中填写 Key")) == "请先在向导中填写 Key"
    assert short_error_text(RuntimeError("boom")) == "boom"
    assert short_error_text("plain") == "plain"


def test_status_bar_mapping_is_shared_with_small_widgets():
    from ui.app import _CODE_MSG_KEYS
    from ui.error_text import CODE_MSG_KEYS

    assert _CODE_MSG_KEYS is CODE_MSG_KEYS
    # 每个错误码子类都有归属（not_configured 自带指引，provider_error 为兜底码）
    for cls in ProviderError.__subclasses__():
        assert cls.code in CODE_MSG_KEYS or cls.code in ("not_configured", "provider_error"), cls
