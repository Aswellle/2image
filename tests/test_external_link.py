"""外部链接统一入口：浏览器打不开时要告诉用户，而不是点了没反应。"""

from __future__ import annotations

import ast
import re
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

import pytest

from config.i18n import _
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


def _wizard_sections(path: Path) -> dict[str, set[str]]:
    """向导源码里的编号分区 → 该分区（到下一个分区头为止）里出现的网址。"""
    src = path.read_text(encoding="utf-8")
    # section_header( 可能被格式化折成多行
    heads = list(re.finditer(r'section_header\(\s*inner, "\d+", _\("(\w+)"\)', src))
    found: dict[str, set[str]] = {}
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(src)
        found[head.group(1)] = {url.rstrip("/") for url in re.findall(r'"(https?://[^"]+)"', src[head.end() : end])}
    return found


def test_menu_registration_links_agree_with_the_wizards():
    """菜单里的注册 / 取 Key 链接：标签沿用向导的分区标题，地址取自该分区里的按钮。

    两处各写一份地址，曾经一处更新、另一处还是旧路径：菜单与向导给用户
    的是两个不同的 Gemini 密钥页，菜单里的 ModelsLab 链接则已经 404。
    """
    from services.application.menu_controller import API_LINKS

    sections: dict[str, set[str]] = {}
    for name in ("wizard_free.py", "wizard_paid.py"):
        sections.update(_wizard_sections(ROOT / "ui" / name))

    listed = {title: url.rstrip("/") for _group, links in API_LINKS for title, url in links}
    assert len(listed) >= 20, "没有解析到菜单里的链接"
    # 每个菜单项都指向向导同一分区里的某个按钮地址
    wrong = {title: url for title, url in listed.items() if url not in sections.get(title, set())}
    assert wrong == {}, wrong
    # 向导里每个带链接的编号分区都在菜单里（已停服的 Stability 除外）
    missing = sorted(title for title, urls in sections.items() if urls and title not in listed)
    assert missing == ["wizard_paid_stability_section_title"], missing


def _cascades(menu) -> list[tuple[str, object]]:
    """菜单里的级联子菜单：(父项标签, 子菜单)。"""
    return [
        (str(menu.entrycget(i, "label")), menu.nametowidget(menu.entrycget(i, "menu")))
        for i in range(menu.index("end") + 1)
        if menu.type(i) == "cascade"
    ]


def test_api_menu_lists_every_link_under_its_wizard_title(app):
    """运行时的接口菜单：两个链接子菜单逐项列出 API_LINKS，标签就是向导的分区标题。

    之前付费链接子菜单里「OpenAI GPT-Image」「Replicate FLUX」是写死的英文，
    切到中文界面也不变；免费链接子菜单只列了 12 个接口里的 7 个。
    """
    from services.application.menu_controller import API_LINKS

    real, _cfg_backup = app
    menubar = real.root.nametowidget(real.root.cget("menu"))
    api = next(sub for label, sub in _cascades(menubar) if _("menu_api") in label)
    listed = [
        [str(group.entrycget(i, "label")).strip() for i in range(group.index("end") + 1)]
        for _label, group in _cascades(api)
    ]

    # 每项是「·  」项目符号 + 向导分区标题
    assert listed == [[f"·  {_(key).strip()}" for key, _url in links] for _group, links in API_LINKS]
    assert all(len(labels) >= 10 for labels in listed), listed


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
