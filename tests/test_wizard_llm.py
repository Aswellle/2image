"""提示词助手模型密钥向导（ui/wizard_llm.py）：状态条实时刷新、DeepSeek 独立分区、预设与文案。

此前状态条只在打开窗口时算一次；DeepSeek 的 Key 输入框挤在编号为 0 的「预设」
分区里；两处预设都标着「推荐」；硅基流动的候选模型清单在向导里另抄一份。
"""

from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path

import pytest

from config.i18n import STRINGS, _, set_language
from config.settings import DEFAULT_CONFIG
from config.theme import DARK_THEME as C
from services.prompt_assistant import _DEEPSEEK_PRESET_MODELS, _SF_MODEL_LABELS, _SF_MODELS, missing_llm_key

ROOT = Path(__file__).resolve().parents[1]


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _destroy(win):
    try:
        if win.winfo_exists():
            win.destroy()
    except tk.TclError:
        pass


def _open_llm(app_obj, **overrides):
    from ui.wizard_llm import LLMWizard

    real, _cfg_backup = app_obj
    saved: dict = {}
    win = LLMWizard(real.root, dict(DEFAULT_CONFIG, **overrides), lambda new_cfg: saved.update(new_cfg))
    return win, saved


def _banner(win) -> str:
    return str(win._banner_lbl.cget("text"))


def _content_rows(win) -> list:
    """向导可滚动内容区里按界面顺序排好的各行（输入框 → 输入井 → 行 → 内容区）。"""
    return win.sf_entry.master.master.master.pack_slaves()


def _badge_of(row):
    """分区头一行返回它的徽标文字，其余行返回 None。"""
    kids = row.winfo_children()
    if kids and isinstance(kids[0], tk.Label) and str(kids[0].cget("bg")) == C["hl_deep"]:
        return str(kids[0].cget("text")).strip()
    return None


def _wizard_links() -> dict[str, str]:
    """向导源码里链接按钮的文案键 → 打开的地址。"""
    pattern = re.compile(r'link_button\(\s*\w+, _\("(\w+)"\), "([^"]+)", self\s*\)')
    return dict(pattern.findall((ROOT / "ui" / "wizard_llm.py").read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def _no_disk_write(monkeypatch):
    monkeypatch.setattr("config.settings.save_config", lambda _cfg: None)


@pytest.fixture(autouse=True)
def _chinese_copy():
    """横幅文案按中文断言；结束后恢复语言。"""
    set_language("zh-CN")
    yield
    set_language("zh-CN")


# ── missing_llm_key：向导状态条、保存校验与提示词助手共用 ──────────────


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({}, "sf_key"),
        ({"sf_key": "  "}, "sf_key"),
        ({"sf_key": "sk-sf"}, None),
        ({"prompt_llm_preset": "deepseek_pro"}, "deepseek_key"),
        ({"prompt_llm_preset": "deepseek_flash", "sf_key": "sk-sf"}, "deepseek_key"),
        ({"prompt_llm_preset": "deepseek_flash", "deepseek_key": "sk-ds"}, None),
        ({"prompt_llm_preset": "deepseek_v3", "deepseek_key": "sk-ds"}, "sf_key"),
    ],
)
def test_missing_llm_key_follows_the_selected_preset(cfg, expected):
    """选了 DeepSeek 预设就只认 DeepSeek 官方 Key；不认识的预设按硅基流动自动处理。"""
    assert missing_llm_key(cfg) == expected


# ── 状态条随预设与 Key 实时变化 ──────────────────────────────────────


def test_banner_tracks_the_preset_and_the_keys(app):
    """状态条按「所选预设 + 当前输入的 Key」重算，而不是停在打开窗口时的结论。

    之前它只在构建时算一次：把缺的 Key 填上之后还写着「暂时无法使用」，
    反过来切到一个没填 Key 的预设时也还显示「可立即使用」。
    """
    win, _saved = _open_llm(app, sf_key="sk-sf")
    try:
        assert "可立即使用" in _banner(win)

        win.preset_var.set("deepseek_pro")
        text = _banner(win)
        assert "无法使用" in text and "DeepSeek Pro" in text, text

        win.deepseek_var.set("sk-ds")
        text = _banner(win)
        assert "DeepSeek Pro" in text and "可立即使用" in text, text

        win.sf_var.set("")
        assert "可立即使用" in _banner(win), "DeepSeek 预设不依赖硅基流动 Key"

        win.preset_var.set("siliconflow_auto")
        text = _banner(win)
        assert "DeepSeek" in text and "选择" in text, text
    finally:
        _destroy(win)


def test_banner_reports_when_nothing_is_configured(app):
    win, _saved = _open_llm(app)
    try:
        assert _banner(win) == STRINGS["wizard_llm_status_none"]["zh-CN"]
    finally:
        _destroy(win)


def test_save_still_blocks_a_preset_whose_key_is_missing(app):
    win, saved = _open_llm(app, sf_key="sk-sf", prompt_llm_preset="deepseek_pro")
    try:
        win._save()
        assert saved == {}, "缺 DeepSeek Key 时不该保存"
        assert str(win._status_lbl.cget("text")) == _("wizard_llm_warn_deepseek_needed")
        win.deepseek_var.set("sk-ds")
        win._save()
    finally:
        _destroy(win)
    assert saved["prompt_llm_preset"] == "deepseek_pro" and saved["deepseek_key"] == "sk-ds"


# ── 分区结构 ────────────────────────────────────────────────────────


def test_deepseek_has_its_own_numbered_section_with_links(app):
    """DeepSeek 是独立的第 2 个分区：说明卡、Key 输入框、平台与取 Key 两个链接按钮。"""
    win, _saved = _open_llm(app)
    try:
        rows = _content_rows(win)
        badges = [_badge_of(row) for row in rows]
        start = badges.index("2")
        widgets = [c for row in rows[start:] for c in _descendants(row)]
        # 窗口销毁后控件查询会抛 TclError，先把要断言的内容取出来
        entries = [c for c in widgets if isinstance(c, tk.Entry)]
        # 链接按钮是内容区里独立一行的直接子控件；密钥行里的眼睛按钮在更深层
        buttons = [
            str(b.cget("text")) for row in rows[start:] for b in row.winfo_children() if isinstance(b, tk.Button)
        ]
        card = " ".join(str(lbl.cget("text")) for lbl in widgets if isinstance(lbl, tk.Label))
        numbered = [b for b in badges if b is not None]
    finally:
        _destroy(win)

    assert numbered == ["1", "2"], numbered
    assert len(entries) == 1, "DeepSeek 分区应当只有一个密钥输入框"
    assert buttons == [_("wizard_llm_deepseek_platform_btn"), _("wizard_llm_ds_get_key_btn")]
    links = _wizard_links()
    assert links["wizard_llm_deepseek_platform_btn"] == "https://platform.deepseek.com"
    assert links["wizard_llm_ds_get_key_btn"] == "https://platform.deepseek.com/api_keys"
    assert "api.deepseek.com" in card and "硅基流动" in card, card


def test_llm_wizard_header_repeats_the_window_title(app):
    win, _saved = _open_llm(app)
    try:
        header = win.winfo_children()[0]
        title_lbl = next(c for c in header.winfo_children() if isinstance(c, tk.Label))
        assert str(title_lbl.cget("text")) == win.title()
    finally:
        _destroy(win)


def test_siliconflow_key_row_reuses_the_free_wizard_labels(app):
    """同一个接口在两个向导里的密钥行与链接按钮同一套文案、同一个地址。"""
    from ui.wizard_free import ConfigWizard

    real, _cfg_backup = app
    free = ConfigWizard(real.root, dict(DEFAULT_CONFIG), lambda _c: None)
    llm, _saved = _open_llm(app)
    try:
        free_texts = [str(w.cget("text")) for w in _descendants(free) if isinstance(w, (tk.Label, tk.Button))]
        llm_texts = [str(w.cget("text")) for w in _descendants(llm) if isinstance(w, (tk.Label, tk.Button))]
    finally:
        _destroy(free)
        _destroy(llm)
    for text in (_("wz_sf_key_label"), _("wz_sf_register"), _("wz_sf_get_key")):
        assert text in free_texts and text in llm_texts, text

    source = (ROOT / "ui" / "wizard_free.py").read_text(encoding="utf-8")
    for key in ("wz_sf_register", "wz_sf_get_key"):
        free_url = re.search(r'_\("%s"\), "([^"]+)"' % key, source).group(1)
        assert _wizard_links()[key] == free_url, key


# ── 文案 ────────────────────────────────────────────────────────────


def test_presets_mark_only_one_route_as_recommended():
    """「推荐」只标一处：硅基流动自动。DeepSeek Flash 此前也写着「（推荐）」。"""
    marked = [
        key
        for key in ("wizard_llm_preset_auto_title", "wizard_llm_preset_flash_title", "wizard_llm_preset_pro_title")
        if "推荐" in STRINGS[key]["zh-CN"] or "Recommended" in STRINGS[key]["en"]
    ]
    assert marked == ["wizard_llm_preset_auto_title"], marked


def test_privacy_copy_addresses_the_user_not_the_repository():
    """隐私说明讲密钥存在哪、会不会外发；「.gitignore 已排除 config.json」是仓库开发者才关心的事。"""
    joined = "".join(text for key in ("wizard_llm_privacy_1", "wizard_llm_privacy_2") for text in STRINGS[key].values())
    assert "gitignore" not in joined.lower(), joined
    assert "明文" in STRINGS["wizard_llm_privacy_2"]["zh-CN"] and "plain text" in STRINGS["wizard_llm_privacy_2"]["en"]


def test_copy_never_leaks_the_internal_key_name():
    """界面文案不出现 sf_key 这类配置键名（说明文字改用「硅基流动的 Key」）。"""
    leaks = [
        f"{key}[{lang}]"
        for key, locales in STRINGS.items()
        if key.startswith("wizard_llm_")
        for lang, text in locales.items()
        if "sf_key" in text
    ]
    assert leaks == [], leaks


def test_siliconflow_candidate_list_is_taken_from_the_fallback_chain():
    """向导里的候选模型清单取自 services.prompt_assistant 的降级链，不再另抄一份。"""
    import ui.wizard_llm as wz

    # 顺序即调用优先级；展示名去掉日志用的奖牌后缀（等宽字体里只是一个方块）
    assert [name for name, _desc in wz._SF_MODELS_INFO] == [_SF_MODEL_LABELS[m].rstrip(" 🥇") for m in _SF_MODELS]
    assert "🥇" not in "".join(name for name, _desc in wz._SF_MODELS_INFO)
    assert {key for key, _title, _desc in wz._DEEPSEEK_PRESETS_INFO} == set(_DEEPSEEK_PRESET_MODELS)


# ── 提示词助手窗口右上角的密钥状态按钮 ────────────────────────────────


@pytest.mark.parametrize(
    ("overrides", "configured"),
    [
        ({}, False),
        ({"sf_key": "sk-sf"}, True),
        ({"prompt_llm_preset": "deepseek_flash", "sf_key": "sk-sf"}, False),
        ({"prompt_llm_preset": "deepseek_flash", "deepseek_key": "sk-ds"}, True),
        ({"deepseek_key": "sk-ds"}, False),
    ],
)
def test_prompt_wizard_key_button_follows_the_selected_preset(app, overrides, configured):
    """按钮按「所选预设的 Key 是否就绪」显示，而不是只看硅基流动 Key。

    预设是 DeepSeek、只填了硅基流动 Key 时，按钮此前写着「模型已配置」，
    每次生成都失败；反过来只填了 DeepSeek Key 时又一直提示去配置。
    """
    real, _cfg_backup = app
    real.cfg.update(overrides)
    real._open_prompt_wizard()
    pw = real._prompt_wizard
    try:
        expected = _("wizard_model_configured") if configured else _("wizard_configure_key")
        assert str(pw._key_status_btn.cget("text")) == expected
    finally:
        _destroy(pw)
        real._prompt_wizard = None
