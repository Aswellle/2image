"""
tests/test_poll_robustness.py — 异步任务轮询的容错回归
─────────────────────────────────────────────────────────────
提交-轮询型接口在任务创建后已经（可能）计费：单次轮询请求的网络抖动、
非 JSON 响应不得让整笔任务作废，也不得触发重新提交。
"""

from unittest.mock import MagicMock, patch

import pytest
import requests

from services.generation.errors import ProviderInvalidResponseError

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"x" * 2048

# 默认模型 wan2.7 走同步协议；轮询容错针对 wan2.5-t2i-preview 的提交-轮询协议
DASHSCOPE_ASYNC_CFG = {"dashscope_key": "sk", "dashscope_model": "wan2.5-t2i-preview"}


def _timeout():
    return requests.exceptions.ReadTimeout("read timed out")


def test_dashscope_poll_timeout_keeps_waiting_for_task():
    import services.providers.dashscope_qwen as mod

    submit = MagicMock(status_code=200)
    submit.json.return_value = {"output": {"task_id": "task-1"}}
    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "output": {"task_status": "SUCCEEDED", "results": [{"url": "https://cdn.example.com/a.png"}]}
    }
    sess = MagicMock()
    sess.post.return_value = submit
    sess.get.side_effect = [_timeout(), ok]
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        data, used = mod.try_dashscope_qwen("a cat", 512, 512, 7, DASHSCOPE_ASYNC_CFG, lambda _m: None)
    assert data == PNG_BYTES and used.startswith("DashScope/")
    assert sess.get.call_count == 2
    assert sess.post.call_count == 1


def test_dashscope_poll_malformed_body_keeps_waiting():
    import services.providers.dashscope_qwen as mod

    submit = MagicMock(status_code=200)
    submit.json.return_value = {"output": {"task_id": "task-1"}}
    bad = MagicMock(status_code=200)
    bad.json.return_value = ["not", "a", "dict"]
    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "output": {"task_status": "SUCCEEDED", "results": [{"url": "https://cdn.example.com/a.png"}]}
    }
    sess = MagicMock()
    sess.post.return_value = submit
    sess.get.side_effect = [bad, ok]
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        data, _ = mod.try_dashscope_qwen("a cat", 512, 512, 7, DASHSCOPE_ASYNC_CFG, lambda _m: None)
    assert data == PNG_BYTES


def test_replicate_poll_connection_error_keeps_waiting():
    import services.providers.replicate_flux as mod

    submit = MagicMock(status_code=201)
    submit.json.return_value = {"id": "pred-1", "status": "starting"}
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"status": "succeeded", "output": ["https://cdn.example.com/r.png"]}
    sess = MagicMock()
    sess.post.return_value = submit
    sess.get.side_effect = [requests.exceptions.ConnectionError("reset by peer"), ok]
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        data, used = mod.try_replicate("a cat", 512, 512, 7, {"replicate_key": "rk"}, lambda _m: None)
    assert data == PNG_BYTES and used.startswith("Replicate/")
    assert sess.post.call_count == 1


def test_replicate_poll_missing_prediction_fails_fast():
    """轮询 404 说明任务不存在：应立即失败，而不是空转 120 秒。"""
    import services.providers.replicate_flux as mod

    submit = MagicMock(status_code=201)
    submit.json.return_value = {"id": "pred-404", "status": "starting"}
    missing = MagicMock(status_code=404)
    missing.raise_for_status.side_effect = requests.exceptions.HTTPError(response=missing)
    sess = MagicMock()
    sess.post.return_value = submit
    sess.get.return_value = missing
    with patch(f"{mod.__name__}._get_session", return_value=sess), patch("time.sleep"):
        with pytest.raises(ProviderInvalidResponseError):
            mod.try_replicate("a cat", 512, 512, 7, {"replicate_key": "rk"}, lambda _m: None)
    assert sess.get.call_count == 1


def test_bfl_poll_timeout_keeps_waiting():
    import services.providers.bfl_flux as mod

    submit = MagicMock(status_code=200)
    submit.json.return_value = {"id": "job-1", "polling_url": "https://api.bfl.ai/v1/get_result?id=job-1"}
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"status": "Ready", "result": {"sample": "https://cdn.example.com/b.png"}}
    sess = MagicMock()
    sess.post.return_value = submit
    sess.get.side_effect = [_timeout(), ok]
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        data, used = mod.try_bfl_flux("a cat", 512, 512, 7, {"bfl_key": "bk"}, lambda _m: None)
    assert data == PNG_BYTES and used.startswith("BFL/")
    assert sess.post.call_count == 1


def test_fal_result_fetch_error_retries_without_resubmitting():
    import services.providers.fal_flux as mod

    submitted = {"calls": 0}

    def _get(url, **_kwargs):
        if url.endswith("/response"):
            if submitted["calls"] == 0:
                submitted["calls"] += 1
                raise _timeout()
            res = MagicMock(status_code=200)
            res.json.return_value = {"images": [{"url": "https://cdn.example.com/f.png"}]}
            return res
        status = MagicMock(status_code=200)
        status.json.return_value = {"status": "COMPLETED"}
        return status

    sess = MagicMock()
    sess.post.return_value = MagicMock(status_code=200, **{"json": lambda: {"request_id": "req-1"}})
    sess.get.side_effect = _get
    with (
        patch(f"{mod.__name__}._get_session", return_value=sess),
        patch(f"{mod.__name__}._safe_get_image", return_value=PNG_BYTES),
        patch("time.sleep"),
    ):
        data, used = mod.try_fal_flux("a cat", 512, 512, 7, {"fal_key": "fk"}, lambda _m: None)
    assert data == PNG_BYTES and used.startswith("fal.ai/")
    assert sess.post.call_count == 1
