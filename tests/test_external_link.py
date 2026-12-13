"""外部链接统一入口：浏览器打不开时要告诉用户，而不是点了没反应。"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

import pytest
import tkinter as tk

from ui import external_link

ROOT = Path(__file__).resolve().parents[1]


def test_open_url_reports_a_missing_browser(tk_root):
    win = tk.Toplevel(tk_root)
    try:
        with (
            patch.object(external_link.webbrowser, "open", return_value=False) as browser,
            patch("ui.external_link.messagebox.showwarning") as warn,
        ):
            assert external_link.open_url("https://example.invalid/keys", win) is False
        browser.assert_called_once_with("https://example.invalid/keys")
        warn.assert_called_once()
        args, kwargs = warn.call_args
        assert kwargs["parent"] is win
        assert "https://example.invalid/keys" in args[1], "提示里要带上地址，用户可以手动打开"
    finally:
        win.destroy()


def test_open_url_survives_a_broken_url_association():
    """Windows 下 http 关联损坏时 webbrowser 抛 OSError，不能让它落进 Tk 回调被吞。"""
    with (
        patch.object(external_link.webbrowser, "open", side_effect=OSError("no association")),
        patch("ui.external_link.messagebox.showwarning") as warn,
    ):
        assert external_link.open_url("https://example.invalid") is False
    warn.assert_called_once()


def test_open_url_is_quiet_when_the_browser_opens():
    with (
        patch.object(external_link.webbrowser, "open", return_value=True) as browser,
        patch("ui.external_link.messagebox.showwarning") as warn,
    ):
        assert external_link.open_url("https://example.invalid") is True
    browser.assert_called_once()
    warn.assert_not_called()


@pytest.mark.parametrize("language", ["zh-CN", "en"])
def test_the_failure_message_names_the_address(language):
    from config.i18n import set_language

    set_language(language)
    try:
        text = external_link._("link_open_failed", url="https://example.invalid/keys")
    finally:
        set_language("zh-CN")
    assert "https://example.invalid/keys" in text


def test_links_are_only_opened_through_the_shared_helper():
    """界面与菜单不再直接调 webbrowser.open：绕过统一入口等于绕过失败提示。"""
    callers = []
    for folder in ("ui", "services/application"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "open"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "webbrowser"
                ):
                    callers.append(path.relative_to(ROOT).as_posix())
    assert callers == ["ui/external_link.py"], callers
