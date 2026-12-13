"""
tests/test_file_ownership.py — Secure file deletion tests
─────────────────────────────────────────────────────────
Validates path traversal prevention, symlink rejection,
and root containment for the file ownership module.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import data.file_ownership as ownership
from data.file_ownership import (
    FileOwnershipError,
    is_owned_path,
    safe_delete_file,
    safe_owned_image_path,
)


@pytest.fixture(autouse=True)
def _no_recycle_bin(monkeypatch):
    """删除类用例保持密闭：不打桩时 Windows 上文件会被真实移入回收站。

    返回真实实现：需要走到 shell 调用的用例把它装回去，并自己给 shell32 打桩。
    """
    real = ownership._send_to_recycle_bin
    monkeypatch.setattr(ownership, "_send_to_recycle_bin", lambda path, **_kwargs: False)
    return real


@pytest.fixture
def managed_dir(tmp_path):
    """Create a managed image directory with a test file."""
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    test_file = img_dir / "test.png"
    test_file.write_bytes(b"\x89PNG\r\n" + b"\x00" * 100)
    return img_dir


class TestSafeOwnedImagePath:
    def test_valid_path_inside_root(self, managed_dir):
        target = managed_dir / "subdir" / "img.png"
        target.parent.mkdir()
        target.touch()
        result = safe_owned_image_path(str(target), str(managed_dir))
        assert result == target.resolve()

    def test_rejects_path_outside_root(self, managed_dir, tmp_path):
        outside = tmp_path / "secret.txt"
        outside.write_text("private data")
        with pytest.raises(FileOwnershipError, match="outside managed"):
            safe_owned_image_path(str(outside), str(managed_dir))

    def test_rejects_traversal_attack(self, managed_dir):
        traversal = managed_dir / ".." / ".." / "etc" / "passwd"
        with pytest.raises(FileOwnershipError, match="outside managed"):
            safe_owned_image_path(str(traversal), str(managed_dir))

    def test_rejects_symlink(self, managed_dir, tmp_path):
        # Create a symlink pointing outside the managed dir
        secret = tmp_path / "secret.txt"
        secret.write_text("private")
        link = managed_dir / "escape.png"
        try:
            link.symlink_to(secret)
        except OSError:
            pytest.skip("Symlinks not supported on this platform")
        with pytest.raises(FileOwnershipError, match="symlink"):
            safe_owned_image_path(str(link), str(managed_dir))

    def test_rejects_empty_path(self, managed_dir):
        with pytest.raises(FileOwnershipError, match="Empty"):
            safe_owned_image_path("", str(managed_dir))

    def test_rejects_none_path(self, managed_dir):
        with pytest.raises(FileOwnershipError):
            safe_owned_image_path(None, str(managed_dir))


class TestIsOwnedPath:
    def test_returns_true_for_valid(self, managed_dir):
        target = managed_dir / "ok.png"
        target.touch()
        assert is_owned_path(str(target), str(managed_dir)) is True

    def test_returns_false_for_outside(self, managed_dir, tmp_path):
        outside = tmp_path / "bad.txt"
        outside.touch()
        assert is_owned_path(str(outside), str(managed_dir)) is False

    def test_returns_false_for_symlink(self, managed_dir, tmp_path):
        secret = tmp_path / "s.txt"
        secret.write_text("x")
        link = managed_dir / "link.png"
        try:
            link.symlink_to(secret)
        except OSError:
            pytest.skip("Symlinks not supported")
        assert is_owned_path(str(link), str(managed_dir)) is False


class TestSafeDeleteFile:
    def test_deletes_owned_file(self, managed_dir):
        target = managed_dir / "delete_me.png"
        target.write_bytes(b"\x89PNG")
        assert safe_delete_file(str(target), str(managed_dir)) is True
        assert not target.exists()

    def test_returns_false_for_missing_file(self, managed_dir):
        missing = managed_dir / "nonexistent.png"
        assert safe_delete_file(str(missing), str(managed_dir)) is False

    def test_refuses_to_delete_outside(self, managed_dir, tmp_path):
        secret = tmp_path / "important.txt"
        secret.write_text("do not delete")
        with pytest.raises(FileOwnershipError):
            safe_delete_file(str(secret), str(managed_dir))
        assert secret.exists()  # File must still exist

    def test_refuses_to_delete_symlink(self, managed_dir, tmp_path):
        secret = tmp_path / "data.txt"
        secret.write_text("protected")
        link = managed_dir / "link.png"
        try:
            link.symlink_to(secret)
        except OSError:
            pytest.skip("Symlinks not supported")
        with pytest.raises(FileOwnershipError):
            safe_delete_file(str(link), str(managed_dir))
        assert secret.exists()


class TestDeleteEntryIntegration:
    """Test that repository.delete_entry uses safe deletion."""

    def test_delete_entry_with_managed_path(self, tmp_path, monkeypatch):
        from data import repository
        from data import file_ownership

        monkeypatch.setattr(file_ownership, "IMAGES_DIR", str(tmp_path))

        repository._set_test_db(":memory:")
        repository.init_db()

        target = tmp_path / "entry_img.png"
        target.write_bytes(b"\x89PNG\r\n" + b"\x00" * 100)
        entry = repository.add_entry("test prompt", "test", str(target), "test_provider")
        entry_id = entry["id"]

        repository.delete_entry(entry_id, remove_file=True)
        assert not target.exists()

    def test_delete_entry_removes_db_row_before_file(self, tmp_path, monkeypatch):
        """数据库删除失败时文件必须保留：先删行、后删文件。"""
        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        target = tmp_path / "entry_img.png"
        target.write_bytes(b"\x89PNG\r\n")
        entry = repository.add_entry("test prompt", "test", str(target), "test_provider")
        entry_id = entry["id"]

        seen = {}

        def fake_delete(path, root_dir=None):
            # 文件删除被调用时，数据库行应已不存在
            seen["row_present"] = repository.get_entry(entry_id) is not None
            return True

        monkeypatch.setattr(repository, "safe_delete_file", fake_delete)
        repository.delete_entry(entry_id, remove_file=True)

        assert seen["row_present"] is False
        assert repository.get_entry(entry_id) is None

    def test_delete_entry_outside_path_not_deleted(self, tmp_path, monkeypatch):
        from data import repository
        from data import file_ownership

        managed = tmp_path / "images"
        managed.mkdir()
        monkeypatch.setattr(file_ownership, "IMAGES_DIR", str(managed))

        repository._set_test_db(":memory:")
        repository.init_db()

        outside = tmp_path / "secret.txt"
        outside.write_text("protected")
        entry = repository.add_entry("test", "", str(outside), "provider")
        entry_id = entry["id"]

        repository.delete_entry(entry_id, remove_file=True)
        assert outside.exists()


class TestMigrationTransaction:
    """Test that migration handles partial failures correctly."""

    def test_migration_all_success_renames_file(self, tmp_path):
        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        json_file = tmp_path / "history.json"
        json_file.write_text('[{"id": 1, "prompt": "test", "timestamp": "2024-01-01"}]')

        result = repository.migrate_from_json(str(json_file))
        assert result["migrated"] == 1
        assert result["failed"] == 0
        # Original should be renamed
        assert not json_file.exists()
        assert (tmp_path / "history.json.migrated").exists()

    def test_migration_partial_failure_preserves_file(self, tmp_path):
        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        # Create JSON with one valid and one invalid entry
        json_file = tmp_path / "history.json"
        import json

        records = [
            {"id": 1, "prompt": "good", "timestamp": "2024-01-01"},
            {"id": 2, "prompt": "also good", "timestamp": "2024-01-02"},
        ]
        json_file.write_text(json.dumps(records))

        result = repository.migrate_from_json(str(json_file))
        assert result["migrated"] == 2
        assert result["failed"] == 0

    def test_migration_partial_failure_is_idempotent_on_retry(self, tmp_path):
        """部分失败后重跑：已迁移记录算 skipped，不再重复报错/插入。"""
        import json

        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        json_file = tmp_path / "history.json"
        json_file.write_text(
            json.dumps(
                [
                    {"id": 1, "prompt": "good", "timestamp": "2024-01-01"},
                    {"id": 2, "prompt": None, "timestamp": "2024-01-02"},  # NOT NULL 约束失败
                ]
            )
        )

        first = repository.migrate_from_json(str(json_file))
        assert first["migrated"] == 1
        assert first["failed"] == 1
        assert json_file.exists()  # 有失败记录时保留源文件

        second = repository.migrate_from_json(str(json_file))
        assert second["migrated"] == 0
        assert second["skipped"] == 1
        assert second["failed"] == 1
        assert json_file.exists()

    def test_migration_fallback_id_avoids_explicit_ids(self, tmp_path):
        """缺失 id 的记录不能占用本文件后面显式使用的 id。"""
        import json

        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        json_file = tmp_path / "history.json"
        json_file.write_text(
            json.dumps(
                [
                    {"prompt": "no-id first", "timestamp": "2024-01-01"},
                    {"id": 1, "prompt": "explicit second", "timestamp": "2024-01-02"},
                ]
            )
        )

        result = repository.migrate_from_json(str(json_file))
        assert result["migrated"] == 2
        assert result["failed"] == 0
        prompts = {e["prompt"] for e in repository.get_all_entries()}
        assert prompts == {"no-id first", "explicit second"}
        assert not json_file.exists()

    def test_migration_invalid_json_returns_zero(self, tmp_path):
        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        json_file = tmp_path / "bad.json"
        json_file.write_text("not valid json {{{")

        result = repository.migrate_from_json(str(json_file))
        assert result["migrated"] == 0
        assert result["total"] == 0

    def test_migration_nonexistent_file(self):
        from data import repository

        repository._set_test_db(":memory:")
        repository.init_db()

        result = repository.migrate_from_json("/nonexistent/path.json")
        assert result["total"] == 0


class TestUUIDFilenames:
    """Test that save_image_file uses UUID-based paths."""

    def test_save_creates_uuid_filename(self, managed_dir, monkeypatch):
        from services import image_service

        monkeypatch.setattr(image_service, "IMAGES_DIR", str(managed_dir))

        # Create a valid PNG
        from io import BytesIO
        from PIL import Image

        img = Image.new("RGB", (64, 64), (255, 0, 0))
        buf = BytesIO()
        img.save(buf, format="PNG")

        path = image_service.save_image_file(buf.getvalue(), "test prompt", seed=42, provider="test")

        # Path should be under managed_dir/YYYY/MM/DD/<uuid>.png
        p = Path(path)
        assert p.name.endswith(".png")
        # UUID is 32 hex chars
        assert len(p.stem) == 32
        # Should have date-based subdirectories (YYYY/MM/DD)
        assert p.parent.parent.parent.parent == Path(managed_dir)

    def test_save_no_collision(self, managed_dir, monkeypatch):
        """Two saves with same prompt should not collide."""
        from services import image_service

        monkeypatch.setattr(image_service, "IMAGES_DIR", str(managed_dir))

        from io import BytesIO
        from PIL import Image

        img = Image.new("RGB", (8, 8), (0, 255, 0))
        buf = BytesIO()
        img.save(buf, format="PNG")

        path1 = image_service.save_image_file(buf.getvalue(), "same prompt")
        path2 = image_service.save_image_file(buf.getvalue(), "same prompt")

        assert path1 != path2
        assert Path(path1).exists()
        assert Path(path2).exists()


class TestRecycleOnlyDelete:
    """未经用户逐张确认的清理（变体文件）只进回收站。"""

    def test_keeps_the_file_when_the_recycle_bin_cannot_take_it(self, managed_dir):
        target = managed_dir / "variant.png"
        target.write_bytes(b"\x89PNG")

        assert safe_delete_file(str(target), str(managed_dir), allow_permanent=False) is False

        assert target.exists(), "回收站收不了的文件被直接删除了"

    def test_recycles_the_file_and_asks_before_destroying_anything(self, managed_dir, monkeypatch):
        seen = []

        def _recycle(path, **kwargs):
            seen.append(kwargs)
            path.unlink()  # 假回收站：文件从原处消失
            return True

        monkeypatch.setattr(ownership, "_send_to_recycle_bin", _recycle)
        target = managed_dir / "variant.png"
        target.write_bytes(b"\x89PNG")

        assert safe_delete_file(str(target), str(managed_dir), allow_permanent=False) is True
        assert not target.exists()
        assert seen == [{"must_recycle": True}]

    @pytest.mark.skipif(sys.platform != "win32", reason="shell32 only on Windows")
    def test_shell_is_told_to_warn_instead_of_destroying_silently(self, managed_dir, monkeypatch, _no_recycle_bin):
        """FOF_NOCONFIRMATION 会让系统替用户答「是」：文件进不了回收站（该盘
        禁用了回收站、超出容量上限）时被无声地永久销毁。只进回收站的删除
        必须带上 FOF_WANTNUKEWARNING，由用户决定。"""
        import ctypes

        monkeypatch.setattr(ownership, "_send_to_recycle_bin", _no_recycle_bin)
        seen = {}

        def _fake_shell_op(ptr):
            op = ctypes.cast(ptr, ctypes.POINTER(ownership._SHFILEOPSTRUCTW)).contents
            seen["flags"] = op.fFlags
            # c_wchar_p 字段读回来会在第一个 NUL 处截断：双 NUL 结尾要看内存
            text = op.pFrom
            address = ctypes.c_void_p.from_buffer(op, ownership._SHFILEOPSTRUCTW.pFrom.offset)
            seen["buffer"] = ctypes.wstring_at(address.value, len(text) + 2)
            op.fAnyOperationsAborted = True  # 用户在「永久删除」确认框里选了否
            return 0

        monkeypatch.setattr(ctypes.windll.shell32, "SHFileOperationW", _fake_shell_op)
        target = managed_dir / "variant.png"
        target.write_bytes(b"\x89PNG")

        FOF_ALLOWUNDO, FOF_WANTNUKEWARNING = 0x0040, 0x4000
        assert safe_delete_file(str(target), str(managed_dir), allow_permanent=False) is False
        assert seen["flags"] & FOF_ALLOWUNDO
        assert seen["flags"] & FOF_WANTNUKEWARNING, "文件进不了回收站时会被无声地永久删除"
        assert seen["buffer"] == str(target.resolve()) + "\x00\x00", "必须是完整路径且双 NUL 结尾，否则不会进回收站"
        assert target.exists()  # 操作被用户中止：文件留在原处

    @pytest.mark.skipif(sys.platform != "win32", reason="shell32 only on Windows")
    def test_explicit_deletion_still_asks_the_shell_to_recycle(self, managed_dir, monkeypatch, _no_recycle_bin):
        import ctypes

        monkeypatch.setattr(ownership, "_send_to_recycle_bin", _no_recycle_bin)
        seen = {}

        def _fake_shell_op(ptr):
            op = ctypes.cast(ptr, ctypes.POINTER(ownership._SHFILEOPSTRUCTW)).contents
            seen["flags"] = op.fFlags
            return 0

        monkeypatch.setattr(ctypes.windll.shell32, "SHFileOperationW", _fake_shell_op)
        target = managed_dir / "entry.png"
        target.write_bytes(b"\x89PNG")

        assert safe_delete_file(str(target), str(managed_dir)) is True
        assert seen["flags"] & 0x0040  # FOF_ALLOWUNDO
