"""图片查看器保存路径回归：覆盖保存必须原子，失败不得截断原图。"""

from __future__ import annotations

import pytest
from PIL import Image


def test_save_to_path_writes_requested_format(tmp_path):
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "out.jpg"
    ImageViewerWindow._save_to_path(Image.new("RGBA", (8, 8), (10, 20, 30, 255)), str(dest))
    assert dest.exists()
    with Image.open(dest) as loaded:
        assert loaded.format == "JPEG"
        assert loaded.size == (8, 8)


def test_save_to_path_keeps_original_on_failure(tmp_path, monkeypatch):
    from ui.viewer import ImageViewerWindow

    dest = tmp_path / "out.png"
    dest.write_bytes(b"original-bytes")

    def _boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Image.Image, "save", _boom)
    with pytest.raises(OSError):
        ImageViewerWindow._save_to_path(Image.new("RGB", (8, 8)), str(dest))
    assert dest.read_bytes() == b"original-bytes"
    assert list(tmp_path.glob("*.tmp")) == []
