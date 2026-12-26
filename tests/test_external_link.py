"""外部链接统一入口：浏览器打不开时要告诉用户，而不是点了没反应。"""

from __future__ import annotations

import ast
import re
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

import pytest

from ui import external_link

ROOT = Path(__file__).resolve().parents[1]
# 三个密钥配置向导：免费 / 付费 / 提示词模型
WIZARD_FILES = ("wizard_free.py", "wizard_paid.py", "wizard_llm.py")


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


def _link_targets(path: Path) -> set[str]:
    """一个源文件里出现的全部网址（去掉末尾斜杠后比较）。"""
    return {url.rstrip("/") for url in re.findall(r'"(https?://[^"]+)"', path.read_text(encoding="utf-8"))}


def test_menu_registration_links_agree_with_the_wizards():
    """菜单里的注册链接与向导里的按钮指向同一页面。

    两处各写一份地址，曾经一处更新、另一处还是旧路径：菜单与向导给用户
    的是两个不同的 Gemini 密钥页，菜单里的 ModelsLab 链接则已经 404。
    """
    menu = _link_targets(ROOT / "services/application/menu_controller.py")
    wizards = set()
    for name in WIZARD_FILES:
        wizards |= _link_targets(ROOT / "ui" / name)

    assert len(menu) >= 10, "没有解析到菜单里的链接"
    assert sorted(menu - wizards) == [], sorted(menu - wizards)


def _wizard_link_rows() -> dict[str, list[str]]:
    """向导源码里每个链接按钮所在的行容器 → 它打开的地址。"""
    rows: dict[str, list[str]] = {}
    pattern = re.compile(r'link_button\(\s*(\w+), _\("\w+"\), "([^"]+)", self\s*\)')
    for name in WIZARD_FILES:
        for parent, url in pattern.findall((ROOT / "ui" / name).read_text(encoding="utf-8")):
            rows.setdefault(f"{name}:{parent}", []).append(url)
    return rows


def test_wizard_link_buttons_open_distinct_pages():
    """同一行里的链接按钮必须指向不同页面。

    硅基流动的「注册」和「获取 API Key」曾指向同一个地址，Gemini 的
    「打开 AI Studio」和「生成 API Key」也是——两个按钮其实是一个动作。
    """
    rows = _wizard_link_rows()
    assert len(rows) >= 12, "没有解析到向导里的链接按钮"
    dupes = {row: urls for row, urls in rows.items() if len(set(urls)) != len(urls)}
    assert dupes == {}, dupes


def test_wizards_open_links_only_through_the_shared_button():
    """向导里的外链按钮只能来自 ui.components.link_button。

    免费向导此前每个接口各配一种底色（绿 / 深绿 / 蓝 / 紫 / 橙），其中
    绿色的「注册」和底部的主按钮「保存并开始使用」是同一种绿；提示词模型
    向导的三个按钮则三种底色。
    """
    for name in WIZARD_FILES:
        src = (ROOT / "ui" / name).read_text(encoding="utf-8")
        assert "open_url(" not in src, f"{name} 绕过共用链接按钮直接调 open_url"
