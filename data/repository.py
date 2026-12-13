"""
data/repository.py — SQLite 历史记录存取层  v4
────────────────────────────────────────────
v4 新增（Phase 1 安全重构）：
  - delete_entry() 使用 data.file_ownership.safe_delete_file() 防止路径穿越
  - migrate_from_json() 改为事务 + report，失败不丢旧数据
  - save_image_file() 改用 UUID 文件名防碰撞
  - 原子文件写入（tempfile + os.replace）

v3 新增：
  tags     TEXT  — 逗号分隔的标签列表
"""

import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta

from config.settings import DB_FILE
from data.file_ownership import safe_delete_file

logger = logging.getLogger(__name__)

# 每个线程持有独立连接，避免跨线程共享和连接泄漏
_thread_local = threading.local()


def _conn() -> sqlite3.Connection:
    if not hasattr(_thread_local, "conn"):
        # 测试用共享缓存内存库以 file: URI 形式传入，需要 uri=True
        conn = sqlite3.connect(DB_FILE, check_same_thread=True, timeout=10, uri=str(DB_FILE).startswith("file:"))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-8000")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys = ON")
        _thread_local.conn = conn
    return _thread_local.conn


# 当前 schema 版本（DATA-004）。新增 schema 变更时 +1 并在
# _MIGRATIONS 中注册步骤；每个步骤必须幂等。
DB_SCHEMA_VERSION = 4


# ─── 初始化 ───────────────────────────────────────────────────
def init_db() -> None:
    """建表，并执行版本化 schema 迁移（升级兼容）。"""
    with _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id          INTEGER PRIMARY KEY,
                timestamp   TEXT    NOT NULL,
                prompt      TEXT    NOT NULL,
                translated  TEXT    DEFAULT '',
                image_path  TEXT    DEFAULT '',
                provider    TEXT    DEFAULT '',
                nickname    TEXT    DEFAULT NULL,
                favorited   INTEGER DEFAULT 0,
                tags        TEXT    DEFAULT ''
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_id ON history(id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON history(timestamp)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_favorited ON history(favorited)")
        # 标签规范化：junction tables
        c.execute("""
            CREATE TABLE IF NOT EXISTS tag (
                id   INTEGER PRIMARY KEY,
                name TEXT UNIQUE NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS entry_tag (
                entry_id INTEGER REFERENCES history(id) ON DELETE CASCADE,
                tag_id   INTEGER REFERENCES tag(id) ON DELETE CASCADE,
                PRIMARY KEY (entry_id, tag_id)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_entry_tag_tag ON entry_tag(tag_id)")
        c.commit()
        _run_schema_migrations(c)

        # Setup FTS5 search
        from data.search import setup_fts5

        setup_fts5(c)


def _migrate_v0_to_v1(c: sqlite3.Connection) -> None:
    """v0（无版本标记的旧库）→ v1：补齐后加的列。

    新库建表时已含全部列，ALTER 会抛 duplicate column —— 静默忽略
    是本步骤幂等性的实现方式。其余错误必须抛出：数据库被锁时列并没有
    加上，吞掉的话版本号照样往前写，下次启动不再补列，历史库从此报
    「no such column」。
    """
    for col_def in [
        "ALTER TABLE history ADD COLUMN nickname  TEXT    DEFAULT NULL",
        "ALTER TABLE history ADD COLUMN favorited INTEGER DEFAULT 0",
        "ALTER TABLE history ADD COLUMN tags      TEXT    DEFAULT ''",
    ]:
        try:
            c.execute(col_def)
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise


def _migrate_v1_to_v2(c: sqlite3.Connection) -> None:
    """v1 → v2：把 history.tags 的 CSV 列迁到 junction 表。

    旧实现以「tag 表非空」判断已迁移，遇到部分迁移（例如先手工建过
    一个标签）会整体跳过，剩余 CSV 标签永远丢失。这里改为按行
    INSERT OR IGNORE，可重复执行，也能补齐任何漏迁的行。
    """
    rows = c.execute("SELECT id, tags FROM history WHERE tags IS NOT NULL AND tags != ''").fetchall()
    for row in rows:
        entry_id = row["id"]
        for tag_name in str(row["tags"]).split(","):
            tag_name = tag_name.strip()
            if not tag_name:
                continue
            c.execute("INSERT OR IGNORE INTO tag (name) VALUES (?)", (tag_name,))
            tag_id = c.execute("SELECT id FROM tag WHERE name = ?", (tag_name,)).fetchone()[0]
            c.execute("INSERT OR IGNORE INTO entry_tag (entry_id, tag_id) VALUES (?, ?)", (entry_id, tag_id))
    c.commit()


def _migrate_v2_to_v3(c: sqlite3.Connection) -> None:
    """v2 → v3：为按天聚合查询建立表达式索引。

    统计看板的连续天数、年度热力图与年度汇总都按 ``substr(timestamp,1,10)``
    聚合；没有该索引时每次都全表扫描并建临时 B-tree。
    """
    c.execute("CREATE INDEX IF NOT EXISTS idx_history_day ON history(substr(timestamp,1,10))")
    c.commit()


def _migrate_v3_to_v4(c: sqlite3.Connection) -> None:
    """v3 → v4：为统计与筛选查询补充覆盖索引。

    - ``idx_history_provider``：Provider 分布 GROUP BY 不再回表
    - ``idx_history_year``：年份列表 DISTINCT 直接走索引
    - ``idx_history_favorited``：收藏计数/只看收藏筛选避免全表扫描
    """
    c.execute("CREATE INDEX IF NOT EXISTS idx_history_provider ON history(provider)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_history_year ON history(substr(timestamp,1,4))")
    c.execute("CREATE INDEX IF NOT EXISTS idx_history_favorited ON history(favorited)")
    c.commit()


# version -> migration step（按版本号升序执行，跳过已应用的版本）
_MIGRATIONS: dict = {
    1: _migrate_v0_to_v1,
    2: _migrate_v1_to_v2,
    3: _migrate_v2_to_v3,
    4: _migrate_v3_to_v4,
}


def _run_schema_migrations(c: sqlite3.Connection) -> None:
    """PRAGMA user_version 驱动的版本化迁移（DATA-004）。

    替代散落的 ALTER ... except pass：每个 schema 变更注册为独立
    步骤，版本号持久化在 DB 中，升级路径可审计、幂等、可跳过。
    """
    current = c.execute("PRAGMA user_version").fetchone()[0]
    for version in sorted(_MIGRATIONS):
        if current < version:
            _MIGRATIONS[version](c)
            c.execute(f"PRAGMA user_version = {version}")
    c.commit()


# ─── 写入 ─────────────────────────────────────────────────────
def add_entry(prompt: str, translated: str, image_path: str, provider: str) -> dict:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO history"
            "(timestamp,prompt,translated,image_path,provider,nickname,favorited,tags)"
            " VALUES (?,?,?,?,?,NULL,0,'')",
            (ts, prompt, translated, image_path, provider),
        )
        c.commit()
        eid = cur.lastrowid
    return {
        "id": eid,
        "timestamp": ts,
        "prompt": prompt,
        "translated": translated,
        "image_path": image_path,
        "provider": provider,
        "nickname": None,
        "favorited": 0,
        "tags": "",
    }


# ─── 读取 ─────────────────────────────────────────────────────
def _keyword_clause(keyword: str) -> tuple:
    """Build the WHERE fragment for a keyword search (DATA-003).

    拉丁字母关键词 → FTS5 前缀查询（O(log N)，不随历史量退化）；
    CJK 关键词 / FTS 不可用 → LIKE 子串查询（unicode61 不切中文）。
    Returns (sql_fragment, params)。片段中的 ``h`` 是 history 表的别名。
    """
    import sqlite3

    from data import search as _search

    if not keyword:
        return "", []
    like = _search.like_pattern(keyword)
    expr = _search.fts_query_expr(keyword)
    if expr is not None and _search.fts_ready():
        try:
            # 先探测一次：FTS 表损坏或查询异常时退回 LIKE，不让搜索整体失败
            _conn().execute("SELECT rowid FROM history_fts WHERE history_fts MATCH ? LIMIT 1", (expr,)).fetchone()
        except sqlite3.Error:
            logger.debug("FTS probe failed for %r — falling back to LIKE", keyword)
        else:
            # 用子查询而不是把命中的 id 取回来再拼 IN (…)：后者最多只能带
            # 回 500 个 id，常见词在大历史库下会静默丢掉更早的记录
            return (
                "(h.id IN (SELECT rowid FROM history_fts WHERE history_fts MATCH ?) OR nickname LIKE ? ESCAPE '\\')",
                [expr, like],
            )
    return "(prompt LIKE ? ESCAPE '\\' OR nickname LIKE ? ESCAPE '\\')", [like, like]


def get_all_entries(
    keyword: str = "", only_favorites: bool = False, tag_filter: str = "", limit: int = 0, offset: int = 0
) -> list:
    clauses, params = [], []
    if only_favorites:
        clauses.append("favorited = 1")
    kw_sql, kw_params = _keyword_clause(keyword)
    if kw_sql:
        clauses.append(kw_sql)
        params += kw_params
    if tag_filter:
        clauses.append("""
            id IN (
                SELECT et.entry_id FROM entry_tag et
                JOIN tag t ON et.tag_id = t.id
                WHERE t.name = ?
            )
        """)
        params.append(tag_filter)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    # CTE computes all tag aggregations in one pass, then LEFT JOIN replaces
    # the previous per-row correlated subquery (N+1 → 1 query).
    sql = (
        "WITH tag_agg AS ("
        "  SELECT et.entry_id, GROUP_CONCAT(t.name, ',') AS tags"
        "  FROM entry_tag et JOIN tag t ON et.tag_id = t.id"
        "  GROUP BY et.entry_id"
        ") "
        "SELECT h.id, h.timestamp, h.prompt, h.translated, h.image_path, "
        "h.provider, h.nickname, h.favorited, COALESCE(ta.tags, '') AS tags "
        "FROM history h "
        f"LEFT JOIN tag_agg ta ON ta.entry_id = h.id {where} ORDER BY h.id DESC"
    )
    if limit > 0:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])
    with _conn() as c:
        rows = c.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_entries_keyset(
    after_id: int = 0, limit: int = 50, keyword: str = "", tag_filter: str = "", only_favorites: bool = False
) -> list:
    """
    Keyset pagination for history browsing.

    More efficient than OFFSET for deep pagination — O(limit) instead of O(offset+limit).

    Args:
        after_id: Return entries with id < after_id (0 = from start).
        limit: Max entries to return.
        keyword: Optional search filter.
        tag_filter: Optional tag filter.
        only_favorites: Only return favorited entries.
    """
    clauses, params = [], []
    if after_id > 0:
        clauses.append("h.id < ?")
        params.append(after_id)
    if only_favorites:
        clauses.append("favorited = 1")
    kw_sql, kw_params = _keyword_clause(keyword)
    if kw_sql:
        clauses.append(kw_sql)
        params += kw_params
    if tag_filter:
        clauses.append("id IN (SELECT et.entry_id FROM entry_tag et JOIN tag t ON et.tag_id = t.id WHERE t.name = ?)")
        params.append(tag_filter)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "WITH tag_agg AS ("
        "  SELECT et.entry_id, GROUP_CONCAT(t.name, ',') AS tags"
        "  FROM entry_tag et JOIN tag t ON et.tag_id = t.id"
        "  GROUP BY et.entry_id"
        ") "
        "SELECT h.id, h.timestamp, h.prompt, h.translated, h.image_path, "
        "h.provider, h.nickname, h.favorited, COALESCE(ta.tags, '') AS tags "
        "FROM history h "
        f"LEFT JOIN tag_agg ta ON ta.entry_id = h.id {where} ORDER BY h.id DESC"
    )
    if limit > 0:
        sql += " LIMIT ?"
        params.append(limit)
    with _conn() as c:
        rows = c.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_entry(entry_id: int):
    with _conn() as c:
        row = c.execute("SELECT * FROM history WHERE id=?", (entry_id,)).fetchone()
        if row is None:
            return None
        entry = dict(row)
        # Derive tags from junction table; legacy history.tags column is always ""
        tags_row = c.execute(
            "SELECT GROUP_CONCAT(t.name, ',') AS tags "
            "FROM entry_tag et JOIN tag t ON et.tag_id = t.id "
            "WHERE et.entry_id = ?",
            (entry_id,),
        ).fetchone()
        entry["tags"] = (tags_row["tags"] or "") if tags_row else ""
    return entry


# ─── 更新 ─────────────────────────────────────────────────────
def rename_entry(entry_id: int, nickname: str) -> None:
    nick = nickname.strip() if nickname else None
    with _conn() as c:
        c.execute("UPDATE history SET nickname=? WHERE id=?", (nick, entry_id))
        c.commit()


def toggle_favorite(entry_id: int, favorited: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE history SET favorited=? WHERE id=?", (1 if favorited else 0, entry_id))
        c.commit()


def update_tags(entry_id: int, tags: str) -> None:
    """Set tags for an entry. tags is comma-separated string.
    Junction tables (tag, entry_tag) are the single source of truth.
    The legacy history.tags CSV column is no longer written.
    """
    with _conn() as c:
        cleaned = ",".join(sorted(set(t.strip() for t in tags.split(",") if t.strip())))

        # Remove old junction entries
        c.execute("DELETE FROM entry_tag WHERE entry_id = ?", (entry_id,))

        # Insert new tags
        for tag_name in cleaned.split(","):
            tag_name = tag_name.strip()
            if not tag_name:
                continue
            c.execute("INSERT OR IGNORE INTO tag (name) VALUES (?)", (tag_name,))
            tag_id = c.execute("SELECT id FROM tag WHERE name = ?", (tag_name,)).fetchone()[0]
            c.execute("INSERT OR IGNORE INTO entry_tag (entry_id, tag_id) VALUES (?, ?)", (entry_id, tag_id))
        c.commit()


# ─── 统计 ─────────────────────────────────────────────────────
def get_all_tags() -> list:
    with _conn() as c:
        rows = c.execute(
            "SELECT t.name, COUNT(et.entry_id) as cnt FROM tag t "
            "JOIN entry_tag et ON t.id = et.tag_id "
            "GROUP BY t.id ORDER BY cnt DESC"
        ).fetchall()
        return [row["name"] for row in rows]


def get_stats() -> dict:
    """
    统计看板数据，返回 dict：
      total        — 总生成数
      favorites    — 收藏数
      today        — 今日生成数
      week         — 近 7 天生成数
      providers    — list of {provider, cnt}
      daily        — list of ("MM-DD", cnt)，最近 7 天
      top_tags     — list of (tag, cnt)，最多 10 个
    """
    with _conn() as c:
        today_str = datetime.now().strftime("%Y-%m-%d")
        # 与下方「近 7 天」趋势图同口径：今天 + 前 6 天（共 7 个自然日）。
        # 用 days=7 会把第 8 天也算进卡片，与柱状图数字对不上。
        week_ago = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
        # 「近 30 天」同理：今天 + 前 29 天；用 days=30 会多算第 31 天
        month_ago = (datetime.now() - timedelta(days=29)).strftime("%Y-%m-%d")

        # 拆成可走索引的独立查询：单条大聚合会让 SQLite 全表扫描，
        # 无法同时利用 favorited / timestamp / 日期表达式索引。
        total = c.execute("SELECT COUNT(*) FROM history").fetchone()[0] or 0
        favorites = c.execute("SELECT COUNT(*) FROM history WHERE favorited=1").fetchone()[0] or 0
        week = c.execute("SELECT COUNT(*) FROM history WHERE timestamp >= ?", (week_ago,)).fetchone()[0] or 0
        month = c.execute("SELECT COUNT(*) FROM history WHERE timestamp >= ?", (month_ago,)).fetchone()[0] or 0
        today = (
            c.execute("SELECT COUNT(*) FROM history WHERE substr(timestamp,1,10) = ?", (today_str,)).fetchone()[0] or 0
        )

        # Provider 分布（idx_history_provider 覆盖索引）
        prov_rows = c.execute(
            "SELECT provider, COUNT(*) as cnt FROM history"
            " WHERE provider != ''"
            " GROUP BY provider ORDER BY cnt DESC LIMIT 10"
        ).fetchall()

        # 近 7 天每日数量（单次 GROUP BY 替代 7 个独立查询）
        week_start = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
        daily_rows = c.execute(
            "SELECT substr(timestamp, 1, 10) AS day, COUNT(*) AS cnt FROM history WHERE timestamp >= ? GROUP BY day",
            (week_start,),
        ).fetchall()
        daily_map = {r["day"]: r["cnt"] for r in daily_rows}
        daily = []
        for i in range(6, -1, -1):
            d = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
            daily.append((d[5:], daily_map.get(d, 0)))  # "MM-DD"

        # Tags 热度 — use junction tables
        tag_rows = c.execute(
            "SELECT t.name, COUNT(et.entry_id) as cnt FROM tag t "
            "JOIN entry_tag et ON t.id = et.tag_id "
            "GROUP BY t.id ORDER BY cnt DESC LIMIT 10"
        ).fetchall()
        top_tags = [(r["name"], r["cnt"]) for r in tag_rows]

    return {
        "total": total,
        "favorites": favorites,
        "today": today,
        "week": week,
        "month": month,
        "providers": [{"provider": r[0], "cnt": r[1]} for r in prov_rows],
        "daily": daily,
        "top_tags": top_tags,
    }


# ─── 删除 ─────────────────────────────────────────────────────
def delete_entry(entry_id: int, remove_file: bool = True) -> None:
    """删除记录，remove_file=True 时同步删除磁盘图片。

    先删数据库行、后删文件：若数据库删除失败（锁/IO 错误），文件必须
    原样保留，否则历史记录会指向一张已不存在的图片；文件删除失败则
    只留下可回收的孤儿文件，不会破坏记录一致性。
    """
    entry = get_entry(entry_id)

    with _conn() as c:
        c.execute("DELETE FROM history WHERE id=?", (entry_id,))
        c.commit()

    if entry and remove_file:
        p = entry.get("image_path", "")
        if p:
            try:
                safe_delete_file(p)
            except (ValueError, FileNotFoundError, OSError) as exc:
                import logging

                logging.getLogger(__name__).warning("Failed to delete image for entry %s: %s", entry_id, exc)


def clear_all_entries(remove_files: bool = False) -> dict:
    """
    Clear history records.

    Args:
        remove_files: If True, also delete associated image files.

    Returns:
        Summary dict with counts of records and files processed.
    """
    result = {"records": 0, "files_removed": 0, "files_failed": 0}

    if remove_files:
        # Collect all image paths before deleting records
        entries = []
        with _conn() as c:
            rows = c.execute("SELECT id, image_path FROM history WHERE image_path != ''").fetchall()
            entries = [dict(r) for r in rows]

    with _conn() as c:
        count = c.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        c.execute("DELETE FROM history")
        c.commit()
        result["records"] = count

    if remove_files:
        for entry in entries:
            try:
                if safe_delete_file(entry["image_path"]):
                    result["files_removed"] += 1
            except (ValueError, OSError):
                result["files_failed"] += 1

    return result


def count_entries(keyword: str = "", only_favorites: bool = False, tag_filter: str = "") -> int:
    """统计历史条数；过滤语义与 get_all_entries 完全一致（FTS/LIKE 同源）。

    侧栏「显示更多」用过滤后的计数替代全库总数，避免筛选态下误导。
    """
    clauses, params = [], []
    if only_favorites:
        clauses.append("favorited = 1")
    kw_sql, kw_params = _keyword_clause(keyword)
    if kw_sql:
        clauses.append(kw_sql)
        params += kw_params
    if tag_filter:
        clauses.append("id IN (SELECT et.entry_id FROM entry_tag et JOIN tag t ON et.tag_id = t.id WHERE t.name = ?)")
        params.append(tag_filter)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with _conn() as c:
        return c.execute(f"SELECT COUNT(*) FROM history h {where}", params).fetchone()[0]


def _legacy_record_exists(c: sqlite3.Connection, record: dict) -> bool:
    """无 id 的旧 JSON 记录是否已经在库里（按时间戳 + 提示词 + 图片路径判重）。"""
    row = c.execute(
        "SELECT 1 FROM history WHERE timestamp=? AND prompt=? AND image_path=? LIMIT 1",
        (
            record.get("timestamp", "") or "",
            record.get("prompt", "") or "",
            record.get("image_path", "") or "",
        ),
    ).fetchone()
    return row is not None


def migrate_from_json(json_path: str) -> dict:
    """
    Migrate records from old JSON format to SQLite.

    Uses a transaction: if any critical error occurs, rolls back.
    Partial failures are recorded but don't lose the original file.

    Returns:
        dict with counts: {"migrated": N, "failed": N, "total": N}
    """
    import json
    import logging

    logger = logging.getLogger(__name__)
    result = {"migrated": 0, "failed": 0, "skipped": 0, "total": 0}

    if not os.path.exists(json_path):
        return result

    try:
        with open(json_path, "r", encoding="utf-8") as f:
            records = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        logger.error("Failed to read JSON migration source: %s", exc)
        return result

    if not isinstance(records, list):
        logger.error("JSON migration source is not a list")
        return result

    result["total"] = len(records)
    migration_errors: list[str] = []

    try:
        with _conn() as c:
            # 缺失 id 的记录从当前最大 id 之后递增，重跑迁移时不会与
            # 上一轮已插入的行碰撞（时间戳回退 id 在重跑时会变）。
            # 先收集本文件的显式 id，回退 id 必须避开它们（无论先后顺序）
            explicit_ids = {r.get("id") for r in records if isinstance(r, dict) and r.get("id")}
            fallback_id = (c.execute("SELECT COALESCE(MAX(id), 0) FROM history").fetchone()[0] or 0) + 1
            while fallback_id in explicit_ids:
                fallback_id += 1
            explicit_seen: set = set()
            for r in records:
                try:
                    if r.get("id"):
                        rid = r.get("id")
                        if rid in explicit_seen:
                            # 同一文件内重复 id：后一条不能当作「已迁移」静默吞掉
                            result["failed"] += 1
                            migration_errors.append(f"duplicate id in source: {rid}")
                            continue
                        explicit_seen.add(rid)
                    else:
                        # 无 id 的旧记录没法靠主键判重：迁移完成后若源文件改名
                        # 失败，下次启动会重跑，这里按内容判重避免重复入库
                        if _legacy_record_exists(c, r):
                            result["skipped"] += 1
                            continue
                        while fallback_id in explicit_ids:
                            fallback_id += 1
                        rid = fallback_id
                        fallback_id += 1
                    cur = c.execute(
                        "INSERT OR IGNORE INTO history"
                        "(id, timestamp, prompt, translated, image_path,"
                        " provider, nickname, favorited, tags)"
                        " VALUES (?,?,?,?,?,?,NULL,0,'')",
                        (
                            rid,
                            r.get("timestamp", ""),
                            r.get("prompt", ""),
                            r.get("translated", ""),
                            r.get("image_path", ""),
                            r.get("provider", ""),
                        ),
                    )
                    if cur.rowcount:
                        result["migrated"] += 1
                    else:
                        # OR IGNORE 可能是 id 已存在（上一轮已迁移）或
                        # NOT NULL 等约束失败；只有行确实存在才算已迁移。
                        exists = c.execute("SELECT 1 FROM history WHERE id=?", (rid,)).fetchone()
                        if exists:
                            result["skipped"] += 1
                        else:
                            result["failed"] += 1
                            migration_errors.append(f"id={rid}: constraint violation")
                except Exception as exc:
                    result["failed"] += 1
                    migration_errors.append(str(exc))

            c.commit()

        # Only rename the original file if EVERY record is now present
        # (migrated this run or already migrated in a previous attempt).
        if result["failed"] == 0 and result["migrated"] + result["skipped"] == result["total"]:
            try:
                os.rename(json_path, json_path + ".migrated")
            except OSError as exc:
                # 改名失败（文件被占用等）不算迁移失败：数据已经在库里，
                # 下次启动重跑时已迁移的记录会被跳过
                logger.warning("Migration complete but could not rename %s: %s", json_path, exc)
            else:
                logger.info(
                    "Migration complete: %d/%d records. Original renamed.",
                    result["migrated"],
                    result["total"],
                )
        else:
            logger.warning(
                "Migration partial: %d/%d records, %d failed. Original NOT renamed to preserve data.",
                result["migrated"],
                result["total"],
                result["failed"],
            )
    except Exception as exc:
        logger.error("Migration transaction failed: %s", exc)
        result["failed"] = result["total"] - result["migrated"]

    return result


def get_phrase_stats(phrase: str) -> dict | None:
    """词条在生成记录中的使用概况（prompt/translated 模糊匹配）。

    返回 {"count": 出现次数, "last": 最近时间}；无记录返回 None。
    LIKE 通配符已转义，词条含 %/_ 时按字面匹配。
    """
    clean = phrase.strip()
    if not clean:
        return None
    pat = "%" + clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with _conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS cnt, MAX(timestamp) AS last FROM history "
            "WHERE prompt LIKE ? ESCAPE '\\' OR translated LIKE ? ESCAPE '\\'",
            (pat, pat),
        ).fetchone()
    if not row or not row["cnt"]:
        return None
    return {"count": row["cnt"], "last": row["last"]}


def get_provider_counts() -> dict[str, int]:
    """全部供应商展示串 → 生成张数（不限条数；成本估算用）。"""
    with _conn() as c:
        rows = c.execute(
            "SELECT provider, COUNT(*) as cnt FROM history WHERE provider != '' GROUP BY provider"
        ).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def get_generation_streak() -> int:
    """连续生成天数：从今天（今天没有则从昨天）往回数，每天至少 1 张。"""
    with _conn() as c:
        days = {r[0] for r in c.execute("SELECT DISTINCT substr(timestamp,1,10) as d FROM history").fetchall()}
    if not days:
        return 0
    cur = datetime.now()
    if cur.strftime("%Y-%m-%d") not in days:
        cur = cur - timedelta(days=1)
    streak = 0
    while cur.strftime("%Y-%m-%d") in days:
        streak += 1
        cur = cur - timedelta(days=1)
    return streak


def get_year_heatmap(year: int) -> dict:
    """
    返回指定年全年每天的生成数量。

    Returns
    -------
    dict  { "YYYY-MM-DD": count }
    仅包含 count > 0 的日期；不在该年的日期不包含。
    """
    start = f"{year}-01-01"
    end = f"{year}-12-31"
    with _conn() as c:
        rows = c.execute(
            "SELECT substr(timestamp,1,10) as day, COUNT(*) as cnt "
            "FROM history "
            # 直接对表达式过滤，让 idx_history_day 走范围查找
            "WHERE substr(timestamp,1,10) >= ? AND substr(timestamp,1,10) <= ? "
            "GROUP BY day",
            (start, end),
        ).fetchall()
    return {row[0]: row[1] for row in rows}


def get_available_years() -> list:
    """
    返回数据库中存在生成记录的所有年份列表（降序）。
    至少包含当前年份。
    """
    from datetime import datetime as _dt

    current_year = _dt.now().year
    with _conn() as c:
        # 去掉 WHERE 上的别名过滤，让 DISTINCT/ORDER BY 直接走
        # idx_history_year 覆盖索引；空/非法年份在 Python 侧过滤。
        rows = c.execute("SELECT DISTINCT substr(timestamp,1,4) AS yr FROM history ORDER BY yr DESC").fetchall()
    years = [int(r[0]) for r in rows if r[0].isdigit()]
    if current_year not in years:
        years.insert(0, current_year)
    return sorted(set(years), reverse=True)


def get_year_stats(year: int) -> dict:
    """返回指定年的汇总统计（总数 / 最活跃月份 / 最活跃单日）。"""
    start = f"{year}-01-01"
    end = f"{year}-12-31"
    with _conn() as c:
        total = c.execute(
            "SELECT COUNT(*) FROM history WHERE substr(timestamp,1,10) >= ? AND substr(timestamp,1,10) <= ?",
            (start, end),
        ).fetchone()[0]
        # 最活跃月
        month_rows = c.execute(
            "SELECT substr(timestamp,1,7) as m, COUNT(*) as cnt "
            "FROM history WHERE substr(timestamp,1,10) >= ? AND substr(timestamp,1,10) <= ? "
            "GROUP BY m ORDER BY cnt DESC LIMIT 1",
            (start, end),
        ).fetchone()
        # 最活跃单日
        day_rows = c.execute(
            "SELECT substr(timestamp,1,10) as d, COUNT(*) as cnt "
            "FROM history WHERE substr(timestamp,1,10) >= ? AND substr(timestamp,1,10) <= ? "
            "GROUP BY d ORDER BY cnt DESC LIMIT 1",
            (start, end),
        ).fetchone()
    return {
        "year": year,
        "total": total,
        "best_month": dict(month_rows) if month_rows else None,
        "best_day": dict(day_rows) if day_rows else None,
    }


# ─── 测试辅助 ─────────────────────────────────────────────────
_test_db_path: str = None


def _set_test_db(path: str = ":memory:") -> None:
    """切换到测试数据库（仅用于单元测试）。

    ``:memory:`` 会转换为共享缓存 URI：同进程内所有线程（例如统计看板
    的后台加载线程）看到同一个内存库。每次调用生成独立名字，避免测试
    之间串数据。
    """
    global DB_FILE, _test_db_path
    if path == ":memory:":
        import uuid

        path = f"file:2image_test_{uuid.uuid4().hex}?mode=memory&cache=shared"
    _test_db_path = path
    DB_FILE = path
    # 重置所有线程的数据库连接
    if hasattr(_thread_local, "conn"):
        try:
            _thread_local.conn.close()
        except Exception:
            pass
        del _thread_local.conn
