"""Tests for config loading edge cases."""

import json
import os
import tempfile
from unittest.mock import patch

import pytest


def test_load_config_corrupt_json_falls_back_to_defaults():
    """Corrupt JSON config must fall back to defaults without crashing."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write("{invalid json ][")
        tmp = f.name
    try:
        with patch("config.settings.CONFIG_FILE", tmp):
            from config.settings import load_config, DEFAULT_CONFIG

            cfg = load_config()
        assert cfg["config_version"] == DEFAULT_CONFIG["config_version"]
        assert cfg["sf_key"] == ""
    finally:
        os.unlink(tmp)


def test_corrupt_config_is_backed_up(tmp_path, monkeypatch):
    """结构损坏的配置在回退默认值前必须留 .corrupt.bak，避免静默丢 Key。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("[1, 2, 3]", encoding="utf-8")
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    cfg = settings.load_config()
    assert cfg["language"] == "zh-CN"
    assert (tmp_path / "config.json.corrupt.bak").exists()


def test_load_config_coerces_string_booleans(tmp_path, monkeypatch):
    """手改配置写成 "false"/"0" 时不得被当成真值（尤其付费 opt-in）。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"paid_auto_opt_in": "false", "pollinations_enabled": "0"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    cfg = settings.load_config()
    assert cfg["paid_auto_opt_in"] is False
    assert cfg["pollinations_enabled"] is False


def test_load_config_coerces_invalid_numeric_values(tmp_path, monkeypatch):
    """非法数字配置不得让 App 启动时的 int()/float() 崩溃。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"sidebar_width": "abc", "paid_daily_budget_usd": "not-a-number"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    cfg = settings.load_config()
    assert cfg["sidebar_width"] == settings.DEFAULT_CONFIG["sidebar_width"]
    assert cfg["paid_daily_budget_usd"] == settings.DEFAULT_CONFIG["paid_daily_budget_usd"]


def test_load_config_empty_file_falls_back_to_defaults():
    """Empty config file must fall back to defaults."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write("")
        tmp = f.name
    try:
        with patch("config.settings.CONFIG_FILE", tmp):
            from config.settings import load_config

            cfg = load_config()
        assert cfg["language"] == "zh-CN"
        assert "sf_key" in cfg
    finally:
        os.unlink(tmp)


def test_load_config_missing_keys_backfilled_from_defaults():
    """Partial config must be backfilled with DEFAULT_CONFIG values."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump({"sf_key": "abc123", "config_version": 2}, f)
        tmp = f.name
    try:
        with patch("config.settings.CONFIG_FILE", tmp):
            from config.settings import load_config

            cfg = load_config()
        assert cfg["sf_key"] == "abc123"
        assert "gemini_key" in cfg  # backfilled
        assert "openai_key" in cfg  # backfilled
        assert cfg["language"] == "zh-CN"  # backfilled
    finally:
        os.unlink(tmp)


def test_save_config_atomic_write_creates_valid_json():
    """save_config must produce a valid JSON file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_config = os.path.join(tmpdir, "config.json")
        with patch("config.settings.CONFIG_FILE", tmp_config), patch("config.settings.APP_DIR", tmpdir):
            from config.settings import save_config, load_config

            save_config({"sf_key": "test_key", "config_version": 2})
            assert os.path.exists(tmp_config)
            cfg = load_config()
            assert cfg["sf_key"] == "test_key"


# ── 尺寸选项 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1024x1024", (1024, 1024)),
        ("1920×1080", (1920, 1080)),  # 乘号分隔同样接受
        (" 768 X 1024 ", (768, 1024)),  # 两侧空白与大写 X 容忍
        ("abc", None),
        ("", None),
        ("2048", None),  # 缺少高度
        ("0x512", None),  # 非正边长
        ("-1x512", None),
        ("99999x512", None),  # 超出合理上限
        ("1.5x512", None),
        (None, None),
        (1234, None),
    ],
)
def test_parse_size(value, expected):
    from config.settings import parse_size

    assert parse_size(value) == expected


def test_every_size_option_parses_back():
    """下拉里的每个选项都必须能被生成入口原样解析。"""
    from config.settings import SIZE_OPTIONS, parse_size

    assert SIZE_OPTIONS
    for option in SIZE_OPTIONS:
        assert parse_size(option) == tuple(int(v) for v in option.split("x"))
    assert len(set(SIZE_OPTIONS)) == len(SIZE_OPTIONS)


def test_load_config_falls_back_when_default_size_is_not_an_option(tmp_path, monkeypatch):
    """手改的 default_size 不在尺寸下拉里时回落默认，生成入口不会拿到非法值。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"default_size": "2048x2048", "sf_key": "keep-me"}), encoding="utf-8")
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    cfg = settings.load_config()
    assert cfg["default_size"] == settings.DEFAULT_CONFIG["default_size"]
    assert cfg["sf_key"] == "keep-me"  # 其余配置不受影响


def test_env_default_size_is_validated_too(tmp_path, monkeypatch):
    import config.settings as settings

    monkeypatch.setattr(settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setenv("TEXTIMG_DEFAULT_SIZE", "not-a-size")

    assert settings.load_config()["default_size"] == settings.DEFAULT_CONFIG["default_size"]


def test_env_default_size_accepts_listed_option(tmp_path, monkeypatch):
    import config.settings as settings

    monkeypatch.setattr(settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setenv("TEXTIMG_DEFAULT_SIZE", "1280x720")

    assert settings.load_config()["default_size"] == "1280x720"
