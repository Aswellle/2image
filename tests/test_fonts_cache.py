"""tests/test_fonts_cache.py — 运行时字体缓存：目录按需创建、原子写入、损坏回退。

打包内已带字体时不应再联网下载；缓存文件损坏时退回打包内的那份，
而不是直接掉到系统字体，也不该因为“文件已存在”而永远不再重下。
"""

from __future__ import annotations

import hashlib
import os

import pytest

import config.fonts as fonts

ENTRY = fonts._DL[0]


class _FakeResponse:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def read(self, _n=-1):
        return self._chunks.pop(0) if self._chunks else b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _NoThread:
    """替身线程：不启动，只记录。"""

    def __init__(self, target=None, daemon=None, **kwargs):
        self.started = False

    def start(self):
        self.started = True


@pytest.fixture
def isolated_fonts(tmp_path, monkeypatch):
    monkeypatch.setattr(fonts._settings, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(fonts.threading, "Thread", _NoThread)
    return tmp_path


# ── 目录与下载 ────────────────────────────────────────────────


def test_fonts_dir_follows_the_data_root_and_is_created_on_demand(isolated_fonts, monkeypatch):
    target = isolated_fonts / "elsewhere"
    monkeypatch.setattr(fonts._settings, "APP_DIR", str(target))
    assert fonts._fonts_dir() == os.path.join(str(target), "fonts")
    assert not target.exists(), "只解析路径不应创建目录"

    dest = os.path.join(fonts._fonts_dir(), "x.ttf")
    payload = hashlib.sha256(b"font-bytes").hexdigest()
    data = b"font-bytes"
    entry = {"file": "x.ttf", "min_bytes": 4, "max_bytes": 100, "sha256": payload}
    monkeypatch.setattr(fonts.urllib.request, "urlopen", lambda req, timeout: _FakeResponse([data]))
    assert fonts._download("https://example.invalid/x.ttf", dest, entry) is True
    with open(dest, "rb") as fh:
        assert fh.read() == data
    assert not os.path.exists(dest + ".part")


def test_failed_replace_leaves_no_font_file_behind(isolated_fonts, monkeypatch):
    dest = os.path.join(fonts._fonts_dir(), "x.ttf")
    entry = {"file": "x.ttf", "min_bytes": 4, "max_bytes": 100}
    monkeypatch.setattr(fonts.urllib.request, "urlopen", lambda req, timeout: _FakeResponse([b"font-bytes"]))

    def _boom(src, dst):
        raise OSError("disk is full")

    monkeypatch.setattr(fonts.os, "replace", _boom)
    assert fonts._download("https://example.invalid/x.ttf", dest, entry) is False
    assert not os.path.exists(dest) and not os.path.exists(dest + ".part")


def test_wrong_checksum_is_never_written(isolated_fonts, monkeypatch):
    dest = os.path.join(fonts._fonts_dir(), "x.ttf")
    entry = {"file": "x.ttf", "min_bytes": 4, "max_bytes": 100, "sha256": "0" * 64}
    monkeypatch.setattr(fonts.urllib.request, "urlopen", lambda req, timeout: _FakeResponse([b"font-bytes"]))
    assert fonts._download("https://example.invalid/x.ttf", dest, entry) is False
    assert not os.path.exists(dest)


# ── 后台下载 ──────────────────────────────────────────────────


def test_bundled_font_stops_the_runtime_download(isolated_fonts, monkeypatch):
    """安装包里已经带了字体：不该每次启动都联网再下一份。"""
    downloads = []
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "C:/fake/bundled.ttf")
    monkeypatch.setattr(fonts, "_download", lambda url, dest, entry: downloads.append(url) or True)

    fonts._bg_download()

    assert downloads == []


def test_corrupt_cache_is_downloaded_again(isolated_fonts, monkeypatch):
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "")
    cached = isolated_fonts / "fonts" / ENTRY["file"]
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"truncated leftover from an interrupted write")
    downloads = []
    monkeypatch.setattr(fonts, "_download", lambda url, dest, entry: downloads.append(dest) or True)

    fonts._bg_download()

    assert downloads == [str(cached)]


def test_intact_cache_is_not_downloaded_again(isolated_fonts, monkeypatch):
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "")
    cached = isolated_fonts / "fonts" / ENTRY["file"]
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"x")
    monkeypatch.setattr(fonts, "_cached_font_ok", lambda path, entry: True)
    downloads = []
    monkeypatch.setattr(fonts, "_download", lambda url, dest, entry: downloads.append(dest) or True)

    fonts._bg_download()

    assert downloads == []


# ── 启动时的字体选择 ──────────────────────────────────────────


def test_init_fonts_falls_back_to_the_bundled_font_when_the_cache_is_corrupt(isolated_fonts, monkeypatch):
    cached = isolated_fonts / "fonts" / ENTRY["file"]
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"not a font")
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "C:/fake/bundled.ttf")
    tried = []

    def _register(path):
        tried.append(path)
        return path.endswith("bundled.ttf")

    monkeypatch.setattr(fonts, "_register_win", _register)

    fonts.init_fonts()

    assert tried == [str(cached), "C:/fake/bundled.ttf"]
    assert fonts.F["_mono"] == ENTRY["family"], "缓存损坏时仍应用上打包内的字体，而不是掉到系统字体"


def test_intact_cache_wins_over_the_bundled_copy(isolated_fonts, monkeypatch):
    cached = isolated_fonts / "fonts" / ENTRY["file"]
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"a real font")
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "C:/fake/bundled.ttf")
    tried = []
    monkeypatch.setattr(fonts, "_register_win", lambda path: tried.append(path) or True)

    fonts.init_fonts()

    assert tried == [str(cached)]
    assert fonts.F["_mono"] == ENTRY["family"]


def test_no_font_anywhere_falls_back_to_the_system_font(isolated_fonts, monkeypatch):
    monkeypatch.setattr(fonts, "_bundled_font_path", lambda name: "")
    monkeypatch.setattr(fonts, "_register_win", lambda path: False)

    fonts.init_fonts()

    assert fonts.F["_mono"] == fonts._SYS_MONO
