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


def test_load_and_save_keep_keys_of_retired_providers(tmp_path):
    """已退役接口的键不再有默认值：用户配置里的残留值原样保留，不删也不改。

    load_config 只用默认值补缺、不按默认值裁剪；save_config 写回的是同一份字典。
    """
    cfg_file = tmp_path / "config.json"
    leftovers = {"together_key": "tk-leftover", "stability_key": "sk-leftover", "stability_model": "ultra"}
    cfg_file.write_text(json.dumps({"config_version": 2, "sf_key": "abc", **leftovers}), encoding="utf-8")
    with patch("config.settings.CONFIG_FILE", str(cfg_file)), patch("config.settings.APP_DIR", str(tmp_path)):
        from config.settings import DEFAULT_CONFIG, load_config, save_config

        for key in leftovers:
            assert key not in DEFAULT_CONFIG
        cfg = load_config()
        assert {key: cfg[key] for key in leftovers} == leftovers
        save_config(cfg)
        reloaded = load_config()
    assert {key: reloaded[key] for key in leftovers} == leftovers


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


@pytest.mark.parametrize("value", ["not-a-size", "0x512", "512", "99999x100", ""])
def test_load_config_falls_back_when_default_size_cannot_be_parsed(tmp_path, monkeypatch, value):
    """手改的 default_size 解析不出像素时回落默认，生成入口不会拿到非法值。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"default_size": value, "sf_key": "keep-me"}), encoding="utf-8")
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    cfg = settings.load_config()
    assert cfg["default_size"] == settings.DEFAULT_CONFIG["default_size"]
    assert cfg["sf_key"] == "keep-me"  # 其余配置不受影响


@pytest.mark.parametrize("value", ["2048x2048", "1536x1024", "1536×1024"])
def test_load_config_keeps_a_custom_default_size(tmp_path, monkeypatch, value):
    """下拉之外的尺寸是用户手改配置定下来的：能解析就照常使用，不能悄悄换回默认。"""
    import config.settings as settings

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"default_size": value}), encoding="utf-8")
    monkeypatch.setattr(settings, "CONFIG_FILE", str(cfg_path))

    assert settings.load_config()["default_size"] == value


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


# ── 配置落盘 ──────────────────────────────────────────────────


def _isolated_settings(tmp_path, monkeypatch):
    import config.settings as settings

    monkeypatch.setattr(settings, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    return settings


def test_save_config_leaves_no_temp_file_behind(tmp_path, monkeypatch):
    settings = _isolated_settings(tmp_path, monkeypatch)

    settings.save_config({"sf_key": "k1"})

    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"sf_key": "k1"}


def test_save_config_failure_keeps_previous_file_and_cleans_up(tmp_path, monkeypatch):
    settings = _isolated_settings(tmp_path, monkeypatch)
    settings.save_config({"sf_key": "good"})

    with pytest.raises(TypeError):
        settings.save_config({"sf_key": object()})  # 无法序列化：写入中途失败

    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]  # 临时文件已清理
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"sf_key": "good"}


def test_save_retries_when_replace_is_transiently_denied(tmp_path, monkeypatch):
    """Windows 上目标文件被杀毒/索引器短暂占用时 os.replace 会报拒绝访问。"""
    import os as _os

    import config.settings as settings

    monkeypatch.setattr(settings, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    real_replace = _os.replace
    attempts: list = []

    def _flaky_replace(src, dst):
        attempts.append(1)
        if len(attempts) <= 2:
            raise PermissionError(13, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(settings.os, "replace", _flaky_replace)
    monkeypatch.setattr(settings.time, "sleep", lambda seconds: None)

    settings.save_config({"sf_key": "k"})

    assert len(attempts) == 3
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"sf_key": "k"}
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_save_gives_up_after_bounded_retries_and_cleans_up(tmp_path, monkeypatch):
    import config.settings as settings

    monkeypatch.setattr(settings, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    attempts: list = []

    def _always_denied(src, dst):
        attempts.append(1)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(settings.os, "replace", _always_denied)
    monkeypatch.setattr(settings.time, "sleep", lambda seconds: None)

    with pytest.raises(PermissionError):
        settings.save_config({"sf_key": "k"})

    assert len(attempts) == settings._REPLACE_ATTEMPTS
    assert [p.name for p in tmp_path.iterdir()] == []


# ── 旧版数据目录迁移 ──────────────────────────────────────────


def test_legacy_migration_never_overwrites_newer_files(tmp_path, monkeypatch):
    """迁移只补缺失文件：新目录里已有的历史库/图片可能比旧目录的新。"""
    settings = _isolated_settings(tmp_path, monkeypatch)
    (tmp_path / "config.json").unlink(missing_ok=True)  # 触发条件：新目录无 config.json
    legacy = tmp_path / "legacy"
    (legacy / "images").mkdir(parents=True)
    (legacy / "history.db").write_bytes(b"OLD-DB")
    (legacy / "images" / "a.png").write_bytes(b"OLD-IMG")
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    (legacy / "debug.log").write_text("old log", encoding="utf-8")
    monkeypatch.setattr(settings, "LEGACY_APP_DIR", str(legacy))
    # 新目录：迁移后生成的数据
    new_images = tmp_path / "images"
    new_images.mkdir()
    (tmp_path / "history.db").write_bytes(b"NEW-DB")
    (new_images / "a.png").write_bytes(b"NEW-IMG")

    assert settings.migrate_legacy_data() is True

    assert (tmp_path / "history.db").read_bytes() == b"NEW-DB"
    assert (new_images / "a.png").read_bytes() == b"NEW-IMG"
    assert (tmp_path / "config.json").exists()  # 缺失的被补上
    assert (tmp_path / "debug.log").read_text(encoding="utf-8") == "old log"
    assert (legacy / "history.db").read_bytes() == b"OLD-DB"  # 旧目录原样保留作备份


def test_legacy_migration_skipped_when_config_already_exists(tmp_path, monkeypatch):
    settings = _isolated_settings(tmp_path, monkeypatch)
    settings.save_config({"sf_key": "k"})
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text('{"sf_key": "stale"}', encoding="utf-8")
    monkeypatch.setattr(settings, "LEGACY_APP_DIR", str(legacy))

    assert settings.migrate_legacy_data() is False
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"sf_key": "k"}
