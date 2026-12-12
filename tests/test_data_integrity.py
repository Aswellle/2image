"""tests/test_data_integrity.py — 历史数据层的完整性回归。

覆盖：
  · 搜索把 % 与 _ 当字面字符，不再被当成 LIKE 通配符
  · 全文检索不再把命中截断在 500 条
  · 「近 30 天」统计窗口确实是 30 个自然日
  · 旧 JSON 迁移在源文件改名失败后重跑不会重复入库
  · 受管目录内的目录本身不会被当成图片删除
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from data import repository
from data.file_ownership import FileOwnershipError, safe_delete_file


@pytest.fixture
def db(in_memory_db):
    repository.init_db()
    return repository


def _insert(timestamp: str, prompt: str, image: str = "", provider: str = "P") -> int:
    with repository._conn() as c:
        cur = c.execute(
            "INSERT INTO history(timestamp,prompt,translated,image_path,provider,nickname,favorited,tags)"
            " VALUES (?,?, '', ?, ?, NULL, 0, '')",
            (timestamp, prompt, image, provider),
        )
        c.commit()
        return cur.lastrowid


# ── 搜索 ──────────────────────────────────────────────────────


def test_cjk_search_treats_like_wildcards_as_literal_characters(db):
    """中文关键词走 LIKE：不转义时「_」能对上任意一个字符。"""
    _insert("2026-01-01 10:00:00", "猫咪_1")
    _insert("2026-01-02 10:00:00", "猫咪x1")
    _insert("2026-01-03 10:00:00", "猫咪A1")
    _insert("2026-01-04 10:00:00", "进度 100% 完成")
    _insert("2026-01-05 10:00:00", "进度 1000 完成")

    assert [e["prompt"] for e in repository.get_all_entries(keyword="猫咪_1")] == ["猫咪_1"]
    # 含中文的关键词整体走 LIKE，其中的 % 必须按字面匹配（纯拉丁关键词走
    # FTS 前缀查询，是另一套语义）
    assert [e["prompt"] for e in repository.get_all_entries(keyword="进度 100%")] == ["进度 100% 完成"]
    assert repository.count_entries(keyword="猫咪_1") == 1


def test_search_falls_back_to_like_when_fts_is_not_ready(db, monkeypatch):
    from data import search

    _insert("2026-01-01 10:00:00", "sunset beach")
    _insert("2026-01-02 10:00:00", "mountain lake")
    monkeypatch.setattr(search, "_FTS_READY", False)

    assert [e["prompt"] for e in repository.get_all_entries(keyword="sunset")] == ["sunset beach"]
    assert repository.count_entries(keyword="lake") == 1


def test_fts_search_is_not_capped_at_500_matches(db):
    """常见词在大历史库下不能静默丢掉第 501 条之后的记录。"""
    total = 520
    for i in range(total):
        _insert(f"2026-01-01 10:00:{i % 60:02d}", f"needle entry {i}", f"{i}.png")

    assert repository.count_entries(keyword="needle") == total
    assert len(repository.get_all_entries(keyword="needle")) == total

    page1 = repository.get_entries_keyset(limit=300, keyword="needle")
    page2 = repository.get_entries_keyset(after_id=page1[-1]["id"], limit=300, keyword="needle")
    assert len(page1) == 300 and len(page2) == 220
    assert len({e["id"] for e in page1 + page2}) == total


def test_search_still_works_when_the_fts_table_is_broken(db):
    """FTS 索引表丢失/损坏时退回 LIKE，而不是让整个搜索失败。"""
    from data import search

    _insert("2026-01-01 10:00:00", "sunset beach")
    with repository._conn() as c:
        c.execute("DROP TABLE history_fts")
        c.commit()
    assert search.fts_ready() is True  # 就绪标志还挂着，但表已经没了

    assert [e["prompt"] for e in repository.get_all_entries(keyword="sunset")] == ["sunset beach"]
    assert repository.count_entries(keyword="beach") == 1


def test_like_pattern_escapes_wildcards_and_backslash():
    from data.search import like_pattern

    assert like_pattern("a%b") == "%a\\%b%"
    assert like_pattern("a_b") == "%a\\_b%"
    assert like_pattern("a\\b") == "%a\\\\b%"


# ── 统计窗口 ──────────────────────────────────────────────────


def test_month_window_covers_exactly_30_calendar_days(db):
    inside = (datetime.now() - timedelta(days=29)).strftime("%Y-%m-%d 09:00:00")
    outside = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d 09:00:00")
    _insert(inside, "inside")
    _insert(outside, "outside")

    stats = repository.get_stats()

    assert stats["total"] == 2
    assert stats["month"] == 1, "「近 30 天」= 今天 + 前 29 天，不应包含第 31 天"


# ── 旧 JSON 迁移 ──────────────────────────────────────────────


def test_json_migration_rerun_after_rename_failure_does_not_duplicate(db, tmp_path, monkeypatch):
    src = tmp_path / "history.json"
    src.write_text(
        json.dumps(
            [
                {"prompt": "no id A", "timestamp": "2024-01-01 10:00:00", "image_path": "a.png"},
                {"prompt": "no id B", "timestamp": "2024-01-02 10:00:00", "image_path": "b.png"},
                {"id": 7, "prompt": "explicit", "timestamp": "2024-01-03 10:00:00", "image_path": "c.png"},
            ]
        ),
        encoding="utf-8",
    )

    def _rename_busy(*args, **kwargs):
        raise OSError("file is busy")

    monkeypatch.setattr(repository.os, "rename", _rename_busy)

    first = repository.migrate_from_json(str(src))
    assert (first["migrated"], first["failed"]) == (3, 0)
    assert src.exists()  # 改名失败，源文件保留

    second = repository.migrate_from_json(str(src))

    assert (second["migrated"], second["skipped"], second["failed"]) == (0, 3, 0)
    assert len(repository.get_all_entries()) == 3, "无 id 的记录不能在重跑时重复入库"


def test_json_migration_dedupes_id_less_records_by_content_not_by_order(db, tmp_path):
    """两条无 id 记录内容不同 → 都保留；完全相同的才算已迁移。"""
    src = tmp_path / "history.json"
    src.write_text(
        json.dumps(
            [
                {"prompt": "same", "timestamp": "2024-01-01 10:00:00", "image_path": "x.png"},
                {"prompt": "same", "timestamp": "2024-01-02 10:00:00", "image_path": "x.png"},  # 时间戳不同
            ]
        ),
        encoding="utf-8",
    )

    result = repository.migrate_from_json(str(src))

    assert result["migrated"] == 2
    assert len(repository.get_all_entries()) == 2


# ── 删除边界 ──────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _no_recycle_bin(monkeypatch):
    from data import file_ownership

    monkeypatch.setattr(file_ownership, "_send_to_recycle_bin", lambda path: False)


def test_safe_delete_refuses_directories_inside_managed_root(tmp_path):
    managed = tmp_path / "images"
    month = managed / "2026" / "12"
    month.mkdir(parents=True)
    image = month / "a.png"
    image.write_bytes(b"img")

    with pytest.raises(FileOwnershipError):
        safe_delete_file(str(month), root_dir=str(managed))
    with pytest.raises(FileOwnershipError):
        safe_delete_file(str(managed), root_dir=str(managed))

    assert image.read_bytes() == b"img"  # 目录及其内容原样保留
    assert safe_delete_file(str(image), root_dir=str(managed)) is True
    assert not image.exists()


def test_delete_entry_with_directory_path_keeps_files(db, tmp_path, monkeypatch):
    from data import file_ownership

    managed = tmp_path / "images"
    (managed / "2026").mkdir(parents=True)
    keep = managed / "2026" / "keep.png"
    keep.write_bytes(b"keep")
    monkeypatch.setattr(file_ownership, "IMAGES_DIR", str(managed))
    eid = _insert("2026-01-01 10:00:00", "bad row", str(managed / "2026"))

    repository.delete_entry(eid, remove_file=True)  # 记录照常删除，不因路径异常中断

    assert repository.get_entry(eid) is None
    assert keep.exists()
