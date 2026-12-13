"""
services/translation/__init__.py — Translation services
───────────────────────────────────────────────────────
任意语言 → 英语：MyMemory GET /get 支持 langpair=Autodetect|en（官方文档
只写了固定语言对；实测返回 detectedLanguage，日文/俄文/法文都能正确识别）。
纯 ASCII 的提示词按英文原样使用，不发请求——接口对「源语言=目标语言」返回
PLEASE SELECT TWO DISTINCT LANGUAGES，且匿名额度只有 5000 字符/天。

另含：
  - 缓存命中不访问网络、不受限流影响（cache 在锁外检查）
  - 限流等待分段可中断（token.cancel() 后 ≤0.1s 响应）
  - q 上限 500 字节：长提示词按空白/字符边界分段翻译再拼回
  - 隐私：文件日志不记录完整译文（仅长度），避免用户提示词
    全文落入 debug.log（§23.3）
"""

import hashlib
import re
import threading
import time
from typing import Callable, Optional

import requests

from services.generation.cancellation import CancellationToken
from services.generation.errors import GenerationCancelled

# MyMemory /get：源语言用 Autodetect，目标固定英语
SOURCE_LANG = "Autodetect"
TARGET_LANG = "en"
# q 的官方上限是 500 字节（UTF-8）；分段时留出余量
MAX_QUERY_BYTES = 500
_CHUNK_BYTES = 480
_DISTINCT_LANGUAGES = "PLEASE SELECT TWO DISTINCT LANGUAGES"

# Rate limiting for MyMemory free tier
_TRANS_LOCK = threading.Lock()
_LAST_DONE = [0.0]
_MIN_INTERVAL = 1.5  # MyMemory free tier recommended interval
_WAIT_STEP = 0.1  # 限流等待的检查粒度（秒）

_ASCII_ONLY = re.compile(r"^[\x00-\x7f]*$")


def has_chinese(text: str) -> bool:
    """Check if text contains Chinese characters."""
    return bool(re.search(r"[一-鿿]", text))


def needs_translation(text: str) -> bool:
    """这段提示词需要先翻译成英语吗？

    含任何非 ASCII 字符（中文、日文、韩文、西里尔字母、带音标的拉丁字母……）
    就交给 MyMemory 自动识别源语言；纯 ASCII 视为英文原样使用。这样英文提示词
    不消耗 5000 字符/天的匿名额度，也避开接口对「源=目标」的拒绝。
    """
    return bool(text) and not _ASCII_ONLY.match(text)


def _log_privacy(log_cb, msg: str, translated: str = "") -> None:
    """UI 回调可见全文，文件日志只落哈希前缀 + 长度（§23.3）。"""
    if log_cb is None:
        return
    if translated:
        digest = hashlib.sha256(translated.encode("utf-8")).hexdigest()[:8]
        log_cb(f"翻译完成（len={len(translated)} hash={digest}）")
    else:
        log_cb(msg)


def _interruptible_wait(seconds: float, token: Optional[CancellationToken]) -> None:
    """分段等待限流间隔，期间响应取消。"""
    if token is None:
        time.sleep(seconds)
        return
    waited = 0.0
    while waited < seconds:
        token.throw_if_cancelled()
        time.sleep(min(_WAIT_STEP, seconds - waited))
        waited += _WAIT_STEP


def _split_query(text: str, max_bytes: int = _CHUNK_BYTES) -> list[str]:
    """按 UTF-8 字节上限切分；优先在空白处断开，中文等无空格文本按字符切。"""
    chunks: list[str] = []
    rest = text
    while len(rest.encode("utf-8")) > max_bytes:
        low, high = 1, len(rest)
        while low < high:
            mid = (low + high + 1) // 2
            if len(rest[:mid].encode("utf-8")) <= max_bytes:
                low = mid
            else:
                high = mid - 1
        cut = low
        space = max(rest.rfind(" ", 0, cut), rest.rfind("\n", 0, cut))
        if space > cut // 2:
            cut = space + 1
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks


def _request_translation(text: str, token: Optional[CancellationToken]) -> tuple[str, bool]:
    """一次 /get 请求。返回 (译文, 是否已是英文)；译文为空表示响应不可用。"""
    # 锁内只做限速等待与时间槽预占：15s 超时的 HTTP 请求若持锁，
    # 最慢请求会串行阻塞所有后续翻译调用
    with _TRANS_LOCK:
        gap = time.time() - _LAST_DONE[0]
        if gap < _MIN_INTERVAL:
            _interruptible_wait(_MIN_INTERVAL - gap, token)
        _LAST_DONE[0] = time.time()
    resp = requests.get(
        "https://api.mymemory.translated.net/get",
        params={"q": text, "langpair": f"{SOURCE_LANG}|{TARGET_LANG}"},
        timeout=15,
    )
    payload = resp.json()
    data = payload.get("responseData") or {}
    translated = str(data.get("translatedText") or "")
    detail = str(payload.get("responseDetails") or "")
    upper = translated.upper()
    if _DISTINCT_LANGUAGES in upper or _DISTINCT_LANGUAGES in detail.upper():
        return text, True  # 识别的源语言就是英语：原样使用
    if translated and "PLEASE SELECT" not in upper and len(translated) > 2:
        return translated, False
    return "", False


def translate_to_en(
    text: str, log_cb: Optional[Callable[[str], None]] = None, token: Optional[CancellationToken] = None
) -> str:
    """把任意语言的文本翻译成英语；失败时原样返回。

    token: 可选取消令牌 —— 限流等待期间每 0.1s 检查一次，
    取消后抛出 GenerationCancelled（而非等满间隔）。
    """
    # Check cache first（锁外快速路径，不受限流影响）
    from services.translation.cache import get_translation_cache

    cache = get_translation_cache()
    cached = cache.get(text)
    if cached is not None:
        return cached

    try:
        chunks = _split_query(text)
        pieces: list[str] = []
        translated_any = False
        for chunk in chunks:
            translated, already_english = _request_translation(chunk, token)
            if already_english:
                pieces.append(chunk)
                continue
            if not translated:
                if log_cb:
                    log_cb("翻译响应不可用（使用原文）")
                return text
            pieces.append(translated)
            translated_any = True
    except GenerationCancelled:
        raise
    except Exception as e:
        if log_cb:
            log_cb(f"翻译失败（使用原文）: {type(e).__name__}")
        return text

    result = " ".join(pieces) if len(pieces) > 1 else pieces[0]
    if not translated_any:
        # 接口识别出源语言就是英语：原文照用，但记下结果避免重复请求
        if log_cb:
            _log_privacy(log_cb, "已是英文，无需翻译")
        cache.put(text, result)
        return result
    _log_privacy(log_cb, "翻译完成", result)
    cache.put(text, result)
    return result


# 旧名字保留给既有调用方与测试；实现已支持任意源语言
translate_zh_to_en = translate_to_en


# Re-export cache
from services.translation.cache import TranslationCache, get_translation_cache

__all__ = [
    "has_chinese",
    "needs_translation",
    "translate_to_en",
    "translate_zh_to_en",
    "TranslationCache",
    "get_translation_cache",
]
