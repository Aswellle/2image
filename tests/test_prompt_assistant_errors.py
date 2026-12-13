"""tests/test_prompt_assistant_errors.py — 提示词助手的失败分类与对外文案。

· 密钥缺失 / 被拒绝是类型化错误：界面据此打开模型密钥配置，而不是匹配
  报错文案里的字样（文案一改、一翻译，匹配就失效）
· 网络超时等与密钥无关的失败不能被当成密钥问题
· 面向用户的失败原因与词数标签跟随界面语言
· 向导的状态标签不再把失败原因截到 100 字符
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock

import services.prompt_assistant as pa
from config.i18n import set_language
from ui.prompt_wizard import PromptWizard


class _Resp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = "upstream said no"

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _keep_language():
    previous = pa.get_language() if hasattr(pa, "get_language") else None
    yield
    set_language("zh-CN")
    assert previous in (None, "zh-CN", "en")


@pytest.fixture
def only_one_model(monkeypatch):
    monkeypatch.setattr(pa, "_SF_MODELS", ["model-a"])


# ── 密钥问题是类型化错误 ──────────────────────────────────────


def test_rejected_key_is_typed_as_a_key_problem(monkeypatch, only_one_model):
    monkeypatch.setattr(pa.requests, "post", lambda *a, **k: _Resp(401))
    with pytest.raises(pa.PromptAssistantKeyError):
        pa._call_siliconflow("bad-key", "a cat", lambda _m: None)


def test_missing_keys_are_typed_as_key_problems():
    with pytest.raises(pa.PromptAssistantKeyError):
        pa.generate_prompt("a cat", {})  # 未配置任何密钥
    with pytest.raises(pa.PromptAssistantKeyError):
        pa.generate_prompt("a cat", {"prompt_llm_preset": "deepseek_flash"})  # 选了官方预设但没填 Key


def test_deepseek_key_rejection_is_typed(monkeypatch):
    monkeypatch.setattr(pa.requests, "post", lambda *a, **k: _Resp(403))
    with pytest.raises(pa.PromptAssistantKeyError):
        pa._call_deepseek("k", "deepseek-flash", "DeepSeek Flash", "msg", lambda _m: None)


def test_unknown_preset_is_routed_like_the_auto_preset(monkeypatch):
    """配置里的预设 ID 不认识时（旧版 ID、手改的配置）走硅基流动，不掉进报错分支。"""
    calls = []
    monkeypatch.setattr(pa, "_call_siliconflow", lambda key, msg, log: calls.append(key) or "a cat, soft light")
    monkeypatch.setattr(pa, "_call_deepseek", lambda *_a: pytest.fail("未知预设不应走 DeepSeek 官方通道"))

    positive, _negative = pa.generate_prompt("a cat", {"sf_key": "sk-sf", "prompt_llm_preset": "deepseek_v3"})

    assert calls == ["sk-sf"]
    assert positive == "a cat, soft light"


def test_normalize_preset_keeps_known_ids_and_defaults_the_rest():
    assert pa.normalize_preset("siliconflow_auto") == "siliconflow_auto"
    assert pa.normalize_preset("deepseek_pro") == "deepseek_pro"
    assert pa.normalize_preset("deepseek_flash") == "deepseek_flash"
    for unknown in ("deepseek_v3", "", None, 7):
        assert pa.normalize_preset(unknown) == "siliconflow_auto", unknown


def test_network_failures_are_not_mistaken_for_key_problems(monkeypatch, only_one_model):
    def _timeout(*_a, **_k):
        raise pa.requests.Timeout("slow")

    monkeypatch.setattr(pa.requests, "post", _timeout)
    with pytest.raises(ValueError) as excinfo:
        pa._call_siliconflow("sk", "a cat", lambda _m: None)
    assert not isinstance(excinfo.value, pa.PromptAssistantKeyError)

    monkeypatch.setattr(pa.requests, "post", lambda *a, **k: _Resp(500))
    with pytest.raises(ValueError) as excinfo:
        pa._call_deepseek("k", "deepseek-flash", "DeepSeek Flash", "msg", lambda _m: None)
    assert not isinstance(excinfo.value, pa.PromptAssistantKeyError)
    assert "HTTP 500" in str(excinfo.value)


# ── 文案跟随语言 ──────────────────────────────────────────────


def test_budget_label_follows_the_language():
    text = " ".join(["word"] * 60)
    set_language("en")
    en = pa.prompt_budget_info(text)["label"]
    set_language("zh-CN")
    zh = pa.prompt_budget_info(text)["label"]
    assert "words" in en and "60" in en
    assert "词" in zh and "60" in zh


def test_failure_messages_follow_the_language(monkeypatch, only_one_model):
    monkeypatch.setattr(pa.requests, "post", lambda *a, **k: _Resp(404))
    set_language("en")
    with pytest.raises(ValueError) as excinfo:
        pa._call_siliconflow("sk", "a cat", lambda _m: None)
    assert "Prompt assistant" in str(excinfo.value)
    assert "model-a" in str(excinfo.value), "候选模型列表仍要附在末尾"


# ── 向导如何呈现失败 ──────────────────────────────────────────


class _Widget:
    def __init__(self):
        self.options: dict = {}

    def config(self, **kwargs):
        self.options.update(kwargs)


def _bare_wizard():
    wizard = PromptWizard.__new__(PromptWizard)
    wizard._param_status = _Widget()
    wizard._status_lbl = _Widget()
    wizard._gen_btn = _Widget()
    wizard._anim_id = None
    wizard._generating = True
    wizard.app = MagicMock()
    wizard.scheduled = []
    wizard.after = lambda _ms, fn=None, *a: wizard.scheduled.append(fn)
    wizard.opened_key_settings = 0
    wizard._open_llm_wizard = lambda: setattr(wizard, "opened_key_settings", 1)
    return wizard


def _run_scheduled(wizard):
    pending, wizard.scheduled = wizard.scheduled, []
    for fn in pending:
        if fn is not None:
            fn()


def test_wizard_shows_the_whole_failure_reason():
    wizard = _bare_wizard()
    reason = (
        "第一行原因。\n\n第二行是恢复步骤，写在换行之后，长度超过一百个字符，用来确认状态标签不会把这句话从中间截断掉。"
        * 2
    )

    wizard._on_error(reason)

    assert reason in wizard._status_lbl.options["text"]


def test_wizard_caps_runaway_error_text():
    wizard = _bare_wizard()
    wizard._on_error("x" * 2000)
    shown = wizard._status_lbl.options["text"]
    assert len(shown) < 410 and shown.endswith("…")


def test_wizard_opens_key_settings_only_for_key_problems():
    wizard = _bare_wizard()
    wizard._on_error("network request failed: API Key mention in an unrelated message", needs_key=False)
    _run_scheduled(wizard)
    assert wizard.opened_key_settings == 0, "不再按文案里的字样判断是否打开密钥配置"

    wizard._on_error("key rejected", needs_key=True)
    _run_scheduled(wizard)  # after(200, …) 排队的回调
    assert wizard.opened_key_settings == 1
