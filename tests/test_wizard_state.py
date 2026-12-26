"""配置向导的状态回归测试（真实 Tk，隔离配置目录）。

· 「下次启动不再显示」勾选项与 show_wizard_on_start 的反向绑定
· 落盘失败不关闭窗口
· 会写进配置的控件都算「未保存的更改」
· 提示词助手向导的状态横幅与实际路由一致
· 向导能保存的键在默认配置里都有一项
"""

from __future__ import annotations

import ast
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

from config.i18n import STRINGS, set_language
from config.settings import DEFAULT_CONFIG

UI_DIR = Path(__file__).resolve().parents[1] / "ui"


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


def _banner_text(win):
    """窗口里以 ✅ / ❌ / ⚠️ 开头的那条状态横幅文字。"""
    stack = [win]
    while stack:
        for child in stack.pop().winfo_children():
            if isinstance(child, tk.Label) and str(child.cget("text")).startswith(("✅", "❌", "⚠️")):
                return str(child.cget("text"))
            stack.append(child)
    return ""


def test_free_wizard_startup_checkbox_roundtrip(app):
    """「下次启动不再显示」勾选项必须与 show_wizard_on_start 反向绑定。

    历史缺陷：初始值取了正向 show_wizard_on_start，默认显示为已勾选；
    且 _save 之后 _on_close 又无条件把 show_wizard_on_start 写成 False，
    导致取消勾选也无法恢复启动显示。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG)
    cfg["show_wizard_on_start"] = True
    saved: dict = {}

    w = ConfigWizard(a.root, cfg, lambda new_cfg: saved.update(new_cfg))
    try:
        assert w.show_wiz_var.get() is False  # 默认不勾选「不再显示」
        w.show_wiz_var.set(True)
        w._save()
    finally:
        _destroy(w)

    assert saved["show_wizard_on_start"] is False


def test_free_wizard_save_failure_keeps_window_and_dirty(app, monkeypatch):
    """配置落盘失败时不能当作已保存关闭窗口，否则用户修改静默丢失。"""
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG)
    w = ConfigWizard(a.root, cfg, lambda _new_cfg: None)
    try:
        w.sf_var.set("sk-test")
        assert w._dirty is True

        def _boom(_cfg):
            raise OSError("disk full")

        monkeypatch.setattr("config.settings.save_config", _boom)
        with patch("ui.wizard_free.messagebox.showerror") as err:
            w._save()
        err.assert_called_once()
        assert w._dirty is True
        assert w.winfo_exists()
    finally:
        _destroy(w)


def test_free_wizard_pollinations_toggle_counts_as_a_change(app):
    """启用 / 停用 Pollinations 会写进配置：不保存就关闭必须先确认。

    此前只有各个 Key 输入框挂了改动跟踪，单独切换这个开关再点关闭，
    改动没有确认就被丢弃。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    w = ConfigWizard(a.root, dict(DEFAULT_CONFIG), lambda _new_cfg: None)
    try:
        w.poll_enabled_var.set(not w.poll_enabled_var.get())
        assert w._dirty is True, "切换 Pollinations 开关不算改动"

        with patch("ui.wizard_free.messagebox.askyesno", return_value=False) as ask:
            w._on_close()
        ask.assert_called_once()
        assert w.winfo_exists(), "选了「不关闭」窗口却关了"
    finally:
        _destroy(w)


def test_free_wizard_startup_checkbox_counts_as_a_change(app):
    """切换「下次启动不再显示」会写进配置：不保存就关闭必须先确认。

    这个复选框此前没挂改动跟踪。从菜单打开向导（启动项已是关闭）后把它
    取消勾选、想下次启动再看到向导，直接关窗口：没有确认提示，关闭时还
    把启动项写回「不显示」，用户的意图静默丢失。
    """
    from ui.wizard_free import ConfigWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG, show_wizard_on_start=False)
    w = ConfigWizard(a.root, cfg, lambda _new_cfg: None)
    try:
        assert w.show_wiz_var.get() is True
        w.show_wiz_var.set(False)
        assert w._dirty is True, "切换启动选项不算改动"

        with patch("ui.wizard_free.messagebox.askyesno", return_value=False) as ask:
            w._on_close()
        ask.assert_called_once()
        assert w.winfo_exists(), "选了「不关闭」窗口却关了"
    finally:
        _destroy(w)


def test_llm_wizard_banner_reports_the_missing_deepseek_key(app):
    """选了 DeepSeek 预设却没填 DeepSeek Key 时，横幅不能说「可立即使用」。

    生成提示词时按预设路由：预设是 Pro / Flash 就只认 DeepSeek Key，缺了直接
    报「需要 DeepSeek API Key」——存了硅基流动 Key 也用不了。
    """
    from ui.wizard_llm import LLMWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG, sf_key="sk-sf", prompt_llm_preset="deepseek_flash")
    set_language("zh-CN")
    w = LLMWizard(a.root, cfg, lambda _new_cfg: None)
    try:
        text = _banner_text(w)
        assert text, "没有找到状态横幅"
        assert "可立即使用" not in text, text
        assert "DeepSeek" in text, text
    finally:
        _destroy(w)

    cfg = dict(DEFAULT_CONFIG, deepseek_key="sk-ds", prompt_llm_preset="deepseek_flash")
    w = LLMWizard(a.root, cfg, lambda _new_cfg: None)
    try:
        assert "DeepSeek Flash" in _banner_text(w)
    finally:
        _destroy(w)


def test_llm_wizard_unknown_preset_falls_back_to_auto(app):
    """配置里的预设 ID 不认识时（旧版 ID、手改的配置）按「硅基流动自动」处理。

    此前窗口里三张预设卡片一张都不选中，保存时也不校验，未知值原样写回。
    """
    from ui.wizard_llm import LLMWizard

    a, _saved_cfg = app
    cfg = dict(DEFAULT_CONFIG, sf_key="sk-sf", prompt_llm_preset="deepseek_v3")
    saved: dict = {}
    w = LLMWizard(a.root, cfg, lambda new_cfg: saved.update(new_cfg))
    try:
        assert w.preset_var.get() == "siliconflow_auto"
        selected = [key for key, parts in w._preset_cards.items() if str(parts[1].cget("text")) == "●"]
        assert selected == ["siliconflow_auto"], f"选中的预设卡片：{selected}"
        w._save()
    finally:
        _destroy(w)
    assert saved["prompt_llm_preset"] == "siliconflow_auto"


def test_free_wizard_subtitle_does_not_promise_autosave():
    """免费配置向导要点「保存并开始使用」才落盘，标题不能写「自动保存」。

    照着旧文案填完 Key 直接关窗口，会被「有未保存的更改」拦下；选了关闭，
    刚填的 Key 全部丢弃。
    """
    for lang in ("zh-CN", "en"):
        text = STRINGS["wz_hdr_subtitle"][lang]
        assert "自动保存" not in text, text
        assert "automatically" not in text.lower(), text


def _wizard_written_keys():
    """三个向导的保存逻辑往 cfg 里写的键（self.cfg["..."] = ...）。"""
    found = set()
    for name in ("wizard_free.py", "wizard_paid.py", "wizard_llm.py"):
        tree = ast.parse((UI_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "cfg"
                    and isinstance(target.slice, ast.Constant)
                ):
                    found.add(target.slice.value)
    return found


def test_wizards_only_write_keys_that_have_defaults():
    """向导能保存的每个键都必须在 DEFAULT_CONFIG 里有一项。

    prompt_llm_preset 曾在整理默认值时被漏掉：配置里没有这一项时全靠各处
    .get() 的兜底字面量，新装的配置文件里也不会出现这个键。
    """
    written = _wizard_written_keys()
    assert len(written) > 20, "没有解析到向导保存的键"
    missing = sorted(written - set(DEFAULT_CONFIG))
    assert missing == [], missing


# ── 密钥输入行：三个向导共用同一个组件 ──────────────────────────────


def _masked_entries(widget):
    for child in widget.winfo_children():
        if isinstance(child, tk.Entry) and str(child.cget("show")) == "*":
            yield child
        yield from _masked_entries(child)


def test_every_key_field_toggles_and_shares_the_idle_outline(app):
    """三个向导的密钥输入行必须来自同一个组件。

    付费向导此前自己抄了一份：点眼睛只去掉掩码、图标不换成「已显示」，
    空闲时的绿边还比另外两个向导粗一倍，看上去像两个产品。
    """
    from ui.icons import glyph
    from ui.wizard_free import ConfigWizard
    from ui.wizard_llm import LLMWizard
    from ui.wizard_paid import PaidWizard

    a, _saved_cfg = app
    problems = []
    for cls in (ConfigWizard, PaidWizard, LLMWizard):
        w = cls(a.root, dict(DEFAULT_CONFIG), lambda _c: None)
        try:
            fields = list(_masked_entries(w))
            if not fields:
                problems.append(f"{cls.__name__} 没有密钥输入框")
            for entry in fields:
                well = entry.master
                if int(well.cget("highlightthickness")) != 1:
                    problems.append(f"{cls.__name__}: 空闲绿边粗细 {well.cget('highlightthickness')} ≠ 1")
                eye = next((c for c in well.winfo_children() if isinstance(c, tk.Button)), None)
                if eye is None:
                    problems.append(f"{cls.__name__}: {entry} 没有显示 / 隐藏按钮")
                    continue
                eye.invoke()
                if str(entry.cget("show")) != "" or str(eye.cget("text")) != glyph("eye_off"):
                    problems.append(
                        f"{cls.__name__}: 点一次眼睛后 show={entry.cget('show')!r} 图标={eye.cget('text')!r}"
                    )
                eye.invoke()
                if str(entry.cget("show")) != "*" or str(eye.cget("text")) != glyph("eye"):
                    problems.append(
                        f"{cls.__name__}: 点两次眼睛后 show={entry.cget('show')!r} 图标={eye.cget('text')!r}"
                    )
        finally:
            _destroy(w)
    assert problems == [], problems


def test_wizards_do_not_hand_roll_key_rows():
    """密钥输入行只许来自 ui.components.key_field，向导里不要再各写一份。"""
    for name in ("wizard_free.py", "wizard_paid.py", "wizard_llm.py"):
        src = (UI_DIR / name).read_text(encoding="utf-8")
        assert "def _eye_btn" not in src, f"{name} 又内联了眼睛按钮"
        assert "def _gb" not in src, f"{name} 又内联了绿边逻辑"
        assert "key_field(" in src, f"{name} 没有使用共用密钥输入行"
