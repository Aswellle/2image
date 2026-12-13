"""tests/test_i18n_unused.py — 无人引用的 i18n key（tools/check_i18n.py --unused）。

STRINGS 里一个 key 只有在生产代码里完全找不到这个字符串时才算死键：
_("key") 之外的动态引用（预设列表、提示文案键、错误码表、f"prefix_{id}"）
都以字面量出现。只靠 f-string 拼出来的 key 登记在
tools/i18n_dynamic_keys.json，这里同时核对那份登记与代码里的取值表一致。
"""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def checker():
    spec = importlib.util.spec_from_file_location("tool_check_i18n", ROOT / "tools" / "check_i18n.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _temp_repo(tmp_path, keys, literals, dynamic=None) -> Path:
    """一个最小的仓库：STRINGS、一段带字面量的 ui 代码，可选动态引用基线。"""
    config = tmp_path / "config"
    config.mkdir()
    entries = ",\n".join(f'    "{key}": {{"zh-CN": "{key}-zh", "en": "{key}-en"}}' for key in keys)
    (config / "i18n.py").write_text(f"STRINGS = {{\n{entries},\n}}\n", encoding="utf-8")
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "panel.py").write_text("\n".join(f'LABEL = "{text}"' for text in literals) + "\n", encoding="utf-8")
    if dynamic is not None:
        baseline = tmp_path / "dynamic.json"
        baseline.write_text(json.dumps({"dynamic": dynamic}, ensure_ascii=False), encoding="utf-8")
    return tmp_path


@pytest.fixture
def isolated(checker, tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(checker, "USED_KEY_DIRS", ["ui"])
    return checker, tmp_path


def _run(cmd, *argv: str) -> int:
    return cmd.main(list(argv))


def test_a_key_nobody_references_fails_the_gate(isolated, capsys):
    checker, repo = isolated
    _temp_repo(repo, ["used_key", "dead_key"], ["used_key"], {})
    # STRINGS 自身的 key 与译文不算引用：否则每个 key 都能“引用”自己
    assert checker.collect_literal_strings() == {"used_key"}

    rc = _run(checker, "--unused", "--baseline", str(repo / "dynamic.json"))

    assert rc == 1
    assert "dead_key" in capsys.readouterr().err


def test_keys_reached_through_fstrings_are_allowed_by_the_baseline(isolated, capsys):
    checker, repo = isolated
    _temp_repo(repo, ["used_key", "dynamic_key"], ["used_key"], {"dynamic_key": "f-string"})

    rc = _run(checker, "--unused", "--baseline", str(repo / "dynamic.json"))

    assert rc == 0
    assert "OK" in capsys.readouterr().out


def test_a_baseline_entry_that_is_gone_from_strings_fails(isolated, capsys):
    checker, repo = isolated
    _temp_repo(repo, ["used_key"], ["used_key"], {"removed_key": "f-string"})

    rc = _run(checker, "--unused", "--baseline", str(repo / "dynamic.json"))

    assert rc == 1
    assert "removed_key" in capsys.readouterr().err


def test_a_baseline_entry_that_gained_a_static_reference_is_reported(isolated, capsys):
    """动态引用改成字面量后，基线登记就该删掉——它已经没有存在的理由。"""
    checker, repo = isolated
    _temp_repo(repo, ["used_key"], ["used_key"], {"used_key": "f-string"})

    rc = _run(checker, "--unused", "--baseline", str(repo / "dynamic.json"))

    assert rc == 0
    assert "可清理" in capsys.readouterr().out


def test_without_a_baseline_the_gate_only_reports(isolated, capsys):
    checker, repo = isolated
    _temp_repo(repo, ["used_key", "dead_key"], ["used_key"])

    rc = _run(checker, "--unused")

    assert rc == 0
    assert "dead_key" in capsys.readouterr().out


def test_a_malformed_baseline_is_refused(isolated):
    checker, repo = isolated
    _temp_repo(repo, ["used_key"], ["used_key"])
    (repo / "bad.json").write_text('{"keys": ["used_key"]}', encoding="utf-8")

    with pytest.raises(SystemExit):
        _run(checker, "--unused", "--baseline", str(repo / "bad.json"))


def test_a_missing_baseline_file_is_an_error(isolated):
    checker, repo = isolated
    _temp_repo(repo, ["used_key"], ["used_key"])

    with pytest.raises(SystemExit):
        _run(checker, "--unused", "--baseline", str(repo / "nowhere.json"))


def test_update_baseline_is_only_for_the_hardcoded_scan(isolated):
    checker, repo = isolated

    assert _run(checker, "--unused", "--update-baseline", str(repo / "x.json")) == 2


def test_the_repository_passes_the_unused_gate(capsys):
    """本仓库的实际状态：948 个 key 都有引用，或在基线里登记为动态引用。"""
    spec = importlib.util.spec_from_file_location("tool_check_i18n_live", ROOT / "tools" / "check_i18n.py")
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)

    assert live.main(["--unused", "--baseline", str(ROOT / "tools" / "i18n_dynamic_keys.json")]) == 0
    assert "OK" in capsys.readouterr().out


def _baseline_keys() -> dict:
    return json.loads((ROOT / "tools" / "i18n_dynamic_keys.json").read_text(encoding="utf-8"))["dynamic"]


def test_the_baseline_err_next_keys_match_the_dialog_codes():
    """err_next_<code> 只在 _DIALOG_CODES 上拼出来：两边不一致就会留下死键。"""
    tree = ast.parse((ROOT / "ui" / "app.py").read_text(encoding="utf-8"))
    codes = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_DIALOG_CODES" for t in node.targets):
            call = node.value
            assert isinstance(call, ast.Call) and len(call.args) == 1
            codes = {element.value for element in call.args[0].elts}
    assert codes, "未找到 _DIALOG_CODES"

    declared = {key for key in _baseline_keys() if key.startswith("err_next_")}
    assert declared == {f"err_next_{code}" for code in codes}


def test_the_baseline_phrase_categories_match_the_category_table():
    from services.phrase_library import PHRASE_CATEGORY_IDS

    declared = {key for key in _baseline_keys() if key.startswith("phrase_cat_")}
    assert declared == {f"phrase_cat_{cid}" for cid in PHRASE_CATEGORY_IDS.values()}


def test_the_baseline_template_categories_match_the_category_table():
    from services.prompt_assistant import CATEGORY_IDS

    declared = {key for key in _baseline_keys() if key.startswith("tmpl_cat_")}
    assert declared == {f"tmpl_cat_{cid}" for cid in CATEGORY_IDS.values()}


def test_every_baselined_key_still_exists(checker):
    strings = checker.load_strings()

    assert set(_baseline_keys()) <= set(strings)
