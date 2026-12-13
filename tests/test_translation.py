"""
tests/test_translation.py — 翻译服务契约（PERF-001 / 任意源语言）
────────────────────────────────────────────────────
覆盖：缓存命中不出网、成功/失败路径、源语言自动识别（Autodetect|en）、
识别为英文时原样返回、超长提示词分段（q 上限 500 字节）、限流等待可取消。
全部 mock HTTP，绝不打真实翻译 API。
"""

import time
from unittest.mock import MagicMock, patch

import pytest

import services.translation as tr
from services.translation import (
    _LAST_DONE,
    _MIN_INTERVAL,
    TranslationCache,
    get_translation_cache,
    has_chinese,
    needs_translation,
    translate_to_en,
    translate_zh_to_en,
)
from services.generation.cancellation import CancellationToken
from services.generation.errors import GenerationCancelled


def _release_rate_limit():
    """让限流窗口已过，避免测试内等待。"""
    _LAST_DONE[0] = time.time() - (_MIN_INTERVAL + 10)


def _mock_ok(translated: str = "a cute cat"):
    resp = MagicMock()
    resp.json.return_value = {"responseData": {"translatedText": translated}}
    return resp


def _mock_distinct():
    resp = MagicMock()
    message = "PLEASE SELECT TWO DISTINCT LANGUAGES"
    resp.json.return_value = {
        "responseData": {"translatedText": message},
        "responseDetails": message,
    }
    return resp


def test_has_chinese():
    assert has_chinese("月亮上的猫")
    assert not has_chinese("a cat on the moon")
    assert not has_chinese("")


def test_needs_translation_accepts_every_non_ascii_script():
    """中文之外的语言同样要先翻译：日文、俄文、带音标的拉丁字母都算。"""
    assert needs_translation("月亮上的猫")
    assert needs_translation("おはようございます")
    assert needs_translation("안녕하세요")
    assert needs_translation("Привет, мир")
    assert needs_translation("café au lait")
    assert needs_translation("🌄 山")
    assert not needs_translation("a cat on the moon")
    assert not needs_translation("")


def test_cache_hit_skips_network():
    cache = get_translation_cache()
    text = f"缓存命中测试{time.time_ns()}"
    cache.put(text, "cached-result")
    with patch("services.translation.requests.get") as mock_get:
        result = translate_to_en(text)
    assert result == "cached-result"
    mock_get.assert_not_called()


def test_success_translates_and_caches():
    _release_rate_limit()
    text = f"一只猫{time.time_ns()}"
    with patch("services.translation.requests.get", return_value=_mock_ok("a cat")):
        result = translate_to_en(text)
    assert result == "a cat"
    # 第二次调用走缓存（不出网）
    with patch("services.translation.requests.get") as mock_get:
        assert translate_to_en(text) == "a cat"
        mock_get.assert_not_called()


def test_request_uses_autodetect_as_the_source_language():
    """MyMemory 的 Autodetect 不在官方文档里，但实测可用：源语言交给它识别。"""
    _release_rate_limit()
    text = f"おはよう{time.time_ns()}"
    captured = {}

    def fake_get(url, params=None, timeout=None):
        captured.update(params)
        return _mock_ok("good morning")

    with patch("services.translation.requests.get", side_effect=fake_get):
        assert translate_to_en(text) == "good morning"
    assert captured["langpair"] == "Autodetect|en"


def test_network_failure_returns_original():
    _release_rate_limit()
    text = f"网络失败原文{time.time_ns()}"
    with patch("services.translation.requests.get", side_effect=ConnectionError("down")):
        result = translate_to_en(text)
    assert result == text  # 失败降级：返回原文
    assert get_translation_cache().get(text) is None  # 失败不缓存


def test_unusable_response_returns_original():
    _release_rate_limit()
    text = f"无效响应原文{time.time_ns()}"
    resp = MagicMock()
    resp.json.return_value = {"responseData": {"translatedText": "PLEASE SELECT TWO"}}
    with patch("services.translation.requests.get", return_value=resp):
        result = translate_to_en(text)
    assert result == text


def test_text_already_in_english_is_used_as_is():
    """接口识别出源语言就是英语时返回 distinct 提示：原样使用并缓存，不重复请求。"""
    _release_rate_limit()
    text = f"a lighthouse at dawn {time.time_ns()}"
    with patch("services.translation.requests.get", return_value=_mock_distinct()):
        assert translate_to_en(text) == text
    assert get_translation_cache().get(text) == text
    with patch("services.translation.requests.get") as mock_get:
        assert translate_to_en(text) == text
    mock_get.assert_not_called()


def test_long_prompt_is_chunked_within_the_api_limit(monkeypatch):
    """q 的官方上限是 500 字节：超长提示词分段翻译，拼回后字符不缺。"""
    monkeypatch.setattr(tr, "_MIN_INTERVAL", 0.0)
    _release_rate_limit()
    text = "明月松间照 清泉石上流 " * 60
    sent: list[str] = []

    def fake_get(url, params=None, timeout=None):
        sent.append(params["q"])
        return _mock_ok("okay chunk")

    with patch("services.translation.requests.get", side_effect=fake_get):
        result = translate_to_en(text)

    assert len(sent) > 1
    assert all(len(chunk.encode("utf-8")) <= tr.MAX_QUERY_BYTES for chunk in sent)
    assert "".join(sent) == text
    assert result == " ".join(["okay chunk"] * len(sent))


def test_split_query_never_drops_characters():
    for text in ("长" * 700, "word " * 300, "第一行\n第二行 " * 40):
        chunks = tr._split_query(text)
        assert "".join(chunks) == text
        assert all(len(chunk.encode("utf-8")) <= tr._CHUNK_BYTES for chunk in chunks)


def test_old_name_still_works_for_callers():
    """translate_zh_to_en 保留为别名：既有调用方与测试不需要一起改。"""
    assert translate_zh_to_en is translate_to_en


def test_cancel_during_rate_limit_wait():
    # 刚调用过 → 需要等待 1.5s；取消令牌已置位 → 立即抛取消
    _LAST_DONE[0] = time.time()
    token = CancellationToken()
    token.cancel()
    with patch("services.translation.requests.get") as mock_get:
        with pytest.raises(GenerationCancelled):
            translate_to_en(f"取消测试{time.time_ns()}", token=token)
    mock_get.assert_not_called()


def test_privacy_log_does_not_leak_full_translation():
    """§23.3: 文件日志不落完整译文（仅长度+hash）。"""
    _release_rate_limit()
    logs: list[str] = []
    secret = f"这是一段绝密提示词内容{time.time_ns()}"
    with patch("services.translation.requests.get", return_value=_mock_ok("translated secret output")):
        translate_to_en(secret, log_cb=logs.append)
    joined = "\n".join(logs)
    assert "translated secret output" not in joined
    assert "len=" in joined and "hash=" in joined


def test_cache_lru_eviction():
    cache = TranslationCache(max_size=2)
    cache.put("a", "1")
    cache.put("b", "2")
    cache.put("c", "3")  # 淘汰 a
    assert cache.get("a") is None
    assert cache.get("b") == "2"
    assert cache.get("c") == "3"
