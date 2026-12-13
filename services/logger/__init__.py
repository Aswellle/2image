"""
services/logger/__init__.py — Logging services
─────────────────────────────────────────────
log_to_file() 是应用主日志通道。PERF-002 改造：
调用线程只做 sanitize + 入队（put_nowait，队满丢弃），磁盘 I/O
（open/write/rotate）全部由单一后台 writer 线程完成 —— 高频生成时
worker 线程不再被同步文件写阻塞。

AsyncLogger 是 stdlib logging 通道的 QueueHandler 实现（结构化 JSON），
供需要 correlation 字段的模块选用。
"""

import logging
import os
import queue
import re
import threading
from datetime import datetime
from typing import Callable, Optional

from config.settings import LOG_FILE

# Re-export async logger components
from services.logger.async_logger import AsyncLogger, get_logger

# ── 异步写线程（PERF-002）──────────────────────────────────────
# 队列里带上有日志当时的目标文件：写盘是异步的，路径在写盘之前变了
# （测试结束还原临时路径）时，晚到的那一行仍写进它该去的文件
_QUEUE: "queue.Queue[Optional[tuple[str, str]]]" = queue.Queue(maxsize=10000)
_WRITER_LOCK = threading.Lock()
_writer_started = False


def _rotate_if_needed(path: str) -> None:
    if path and path.endswith(".log"):
        try:
            if os.path.exists(path) and os.path.getsize(path) > 5 * 1024 * 1024:
                backup = path + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.rename(path, backup)
        except Exception:
            pass


def _write_sync(path: str, msg: str) -> None:
    """实际磁盘写入（仅 writer 线程调用）。"""
    try:
        _rotate_if_needed(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _writer_loop() -> None:
    while True:
        item = _QUEUE.get()
        try:
            if item is None:  # shutdown sentinel
                break
            path, msg = item
            _write_sync(path, msg)
        finally:
            _QUEUE.task_done()  # 未调用 join() 将永久挂起


def _ensure_writer() -> None:
    global _writer_started
    if _writer_started:
        return
    with _WRITER_LOCK:
        if _writer_started:
            return
        t = threading.Thread(target=_writer_loop, name="log-writer", daemon=True)
        t.start()
        _writer_started = True


def log_to_file(msg: str) -> None:
    """异步文件日志：调用线程不入磁盘，绝不阻塞生成/UI 线程。

    入口处统一脱敏：requests 的连接类异常文本会带上完整请求 URL，以
    ``?key=`` 传 Key 的接口如果不处理，Key 会原样落进 debug.log。
    """
    try:
        safe = redact_url_secrets(msg).replace("\n", "\\n").replace("\r", "\\r")
        _ensure_writer()
        try:
            _QUEUE.put_nowait((LOG_FILE, safe))
        except queue.Full:
            pass  # 背压时丢弃日志，绝不阻塞业务线程
    except Exception:
        pass


def flush_logs(timeout: float = 2.0) -> None:
    """等待队列中已排队的日志落盘（用于测试/优雅退出）。

    带 timeout 上限轮询 unfinished_tasks，超时即返回（writer
    死亡等异常情况下不再无限等待）。
    """
    import time as _time

    try:
        _ensure_writer()
        deadline = _time.monotonic() + max(0.0, float(timeout))
        while _QUEUE.unfinished_tasks > 0 and _time.monotonic() < deadline:
            _time.sleep(0.02)
    except Exception:
        pass


def make_log_callback(ui_cb: Optional[Callable[[str], None]] = None) -> Callable[[str], None]:
    """Create a logger that writes to file and optionally to UI."""

    def _cb(msg: str) -> None:
        log_to_file(msg)
        if ui_cb:
            ui_cb(msg)

    return _cb


# ── 日志脱敏 ──────────────────────────────────────────────────
# URL 查询串里可能携带凭证的参数名（大小写不敏感）
_SECRET_QUERY_RE = re.compile(r"(?i)([?&](?:key|api[_-]?key|apikey|token|access[_-]?token|sig|signature)=)[^&\s'\"<]+")


def redact_url_secrets(text: str) -> str:
    """把 URL 查询串里的凭证参数值替换为掩码。

    requests 的连接类异常文本会带上完整请求路径与查询串；以 ``?key=``
    传 Key 的接口（如 Pollinations）如果不脱敏，Key 会随异常文本进入
    调试日志、界面日志与错误提示。
    """
    if not text:
        return text
    return _SECRET_QUERY_RE.sub(r"\1***", text)


# ── stdlib logging → 调试日志 ──────────────────────────────────
_BRIDGE_INSTALLED = False


class _FileLogHandler(logging.Handler):
    """把 stdlib logging 的记录转进应用调试日志。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            log_to_file(f"[{record.levelname}] {record.name}: {self.format(record)}")
        except Exception:
            pass


def install_stdlib_bridge(level: int = logging.WARNING) -> None:
    """把 stdlib logging 的 WARNING 及以上记录并入 debug.log（幂等）。

    应用从未给 logging 配置 handler：有控制台时记录打到 stderr，发布版
    的 stderr 为 None，数据层迁移、全文索引、网络库重试等告警会全部丢失。
    """
    global _BRIDGE_INSTALLED
    if _BRIDGE_INSTALLED:
        return
    with _WRITER_LOCK:
        if _BRIDGE_INSTALLED:
            return
        handler = _FileLogHandler()
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger().addHandler(handler)
        _BRIDGE_INSTALLED = True


__all__ = [
    "log_to_file",
    "flush_logs",
    "make_log_callback",
    "install_stdlib_bridge",
    "redact_url_secrets",
    "AsyncLogger",
    "get_logger",
]
