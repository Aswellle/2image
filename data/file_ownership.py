"""
data/file_ownership.py — Secure file deletion
───────────────────────────────────────────────
Prevents path traversal and symlink attacks when deleting
generated images.  All file operations MUST go through
``safe_owned_image_path()`` before touching the filesystem.

Deletion goes to the Windows Recycle Bin (SHFileOperationW with
FOF_ALLOWUNDO) so a misclick stays recoverable. Permanent unlink is
only the fallback for deletions the user asked for (``allow_permanent``);
automatic cleanup can only move files to the Recycle Bin.
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from config.settings import IMAGES_DIR

if sys.platform == "win32":
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        """shell32.SHFileOperationW 的参数块。"""

        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]


class FileOwnershipError(ValueError):
    """Raised when a path is outside the managed image directory."""


def safe_owned_image_path(image_path: str | None, root_dir: str | None = None) -> Path:
    """
    Validate that ``image_path`` is strictly inside ``root_dir``.

    Returns the resolved Path on success.
    Raises FileOwnershipError on traversal/symlink escape.
    """
    root = Path(root_dir or IMAGES_DIR).resolve()

    if not image_path:
        raise FileOwnershipError("Empty image path")

    target = Path(image_path).resolve(strict=False)

    # Reject symlinks — they could point outside the root
    if target.is_symlink():
        raise FileOwnershipError(f"Refusing to operate on symlink: {image_path}")

    # Containment check: target must be root or under root
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise FileOwnershipError(f"Image path '{image_path}' is outside managed directory '{root}'") from exc

    return target


def is_owned_path(image_path: str | None, root_dir: str | None = None) -> bool:
    """Return True if path is safely inside root_dir (non-raising)."""
    try:
        safe_owned_image_path(image_path, root_dir)
        return True
    except FileOwnershipError:
        return False


def _send_to_recycle_bin(path: Path, must_recycle: bool = False) -> bool:
    """Move ``path`` to the Windows Recycle Bin.

    Non-Windows, a shell failure or an aborted operation returns False, so
    the caller decides what happens to the file.

    ``must_recycle``：文件进不了回收站（该盘禁用了回收站、超出回收站的
    容量上限）时，系统本来会问「是否永久删除」，而 FOF_NOCONFIRMATION
    会替用户答「是」——文件被无声地永久销毁。带上 FOF_WANTNUKEWARNING
    让这一问照常出现（它部分覆盖 FOF_NOCONFIRMATION）：用户选否，操作
    中止，这里返回 False。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400
        FOF_WANTNUKEWARNING = 0x4000

        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # 必须是完整路径且双 NUL 结尾：不带完整路径的删除不会进回收站
        op.pFrom = str(path) + "\x00"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        if must_recycle:
            op.fFlags |= FOF_WANTNUKEWARNING
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        # 返回 0 也可能只是「操作被中止」：用户选了否，或被系统静默中止
        return rc == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


def safe_delete_file(image_path: str | None, root_dir: str | None = None, *, allow_permanent: bool = True) -> bool:
    """
    Safely delete a file that must be inside the managed directory.

    Returns True if the file was removed from its location (moved to the
    Recycle Bin, or — only when ``allow_permanent`` is set — unlinked).
    False if it didn't exist, or if it was kept because the Recycle Bin
    could not take it.

    ``allow_permanent``（默认）：用户明确发起的删除（例如删除历史记录），
    回收站不可用时直接删除。设为 False（未经用户逐张确认的自动清理）：
    只进回收站，进不去就留在原地，由调用方告诉用户文件在哪。
    """
    path = safe_owned_image_path(image_path, root_dir)
    if path.is_dir():
        # 只处理图片文件。受管目录本身也算「在根目录内」，把目录交给
        # 回收站操作会连带清掉里面的全部图片——调用方从未表达这个意思。
        raise FileOwnershipError(f"Refusing to delete a directory: {path}")
    if path.exists() and not path.is_symlink():
        if allow_permanent:
            if not _send_to_recycle_bin(path):
                path.unlink()
            return True
        return _send_to_recycle_bin(path, must_recycle=True)
    return False
