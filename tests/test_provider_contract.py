"""
tests/test_provider_contract.py — Provider 通用契约测试 harness
────────────────────────────────────────────────────────────────
覆盖覆盖率最低的 6 个 provider 的关键路径（TEST-001）：

  · 成功路径（b64 / URL 下载 / 轮询）
  · 401 认证失败（不得静默成功）
  · 429 限流（退避后重试成功）
  · 5xx / 业务错误 → ValueError/RuntimeError

全部通过 patch 模块级 `_get_session` / `_safe_get_image` / time.sleep 实现，
绝不打公网 API（tests/fakes 同一原则）。
"""

import base64
from unittest.mock import MagicMock, patch

import pytest

from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderTransientError,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-data" * 16
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def _resp(status=200, json_data=None, content=b"", content_type="application/json"):
    """构造一个 requests.Response 形状的 mock。"""
    m = MagicMock()
    m.status_code = status
    m.headers = {"Content-Type": content_type}
    if json_data is not None:
        m.json.return_value = json_data
    else:
        m.json.side_effect = ValueError("no json")
    m.content = content
    # 支持流式读取（read_bounded 走 iter_content）
    m.iter_content.return_value = iter([content]) if content else iter([])
    m.raise_for_status.return_value = None
    return m


def _fake_session(post=None, get=None):
    sess = MagicMock()
    if post is not None:
        sess.post.return_value = post
    if get is not None:
        sess.get.return_value = get
    return sess


# ── 火山引擎豆包 ───────────────────────────────────────────────


class TestVolcengineArk:
    MOD = "services.providers.volcengine_ark"
    CFG = {"volcengine_key": "vk-test"}

    def test_success_b64(self):
        import services.providers.volcengine_ark as mod

        sess = _fake_session(post=_resp(200, {"data": [{"b64_json": PNG_B64}]}))
        with patch(f"{self.MOD}._get_session", return_value=sess):
            data, used = mod.try_volcengine_ark("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "豆包" in used

    def test_success_url_download(self):
        import services.providers.volcengine_ark as mod

        sess = _fake_session(
            post=_resp(200, {"data": [{"url": "https://cdn.example.com/x.png"}]}),
        )
        # 图片下载已接入 safe_get_image 安全通道（SSRF 校验），mock 其返回
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES) as safe_dl,
        ):
            data, _ = mod.try_volcengine_ark("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES
        safe_dl.assert_called_once_with("https://cdn.example.com/x.png")

    def test_401_auth_error_not_retried(self):
        """401 → ProviderAuthError 立即抛出，不再重试同一 provider。"""
        import services.providers.volcengine_ark as mod
        from services.generation.errors import ProviderAuthError

        sess = _fake_session(post=_resp(401, json_data=None))
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ProviderAuthError):
                mod.try_volcengine_ark("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert sess.post.call_count == 1

    def test_429_backoff_then_success(self):
        import services.providers.volcengine_ark as mod

        ok = _resp(200, {"data": [{"b64_json": PNG_B64}]})
        sess = _fake_session(post=_resp(429, json_data=None))
        sess.post.side_effect = [_resp(429, json_data=None), ok]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_volcengine_ark("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_empty_items_raises(self):
        import services.providers.volcengine_ark as mod

        sess = _fake_session(post=_resp(200, {"data": []}))
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ProviderInvalidResponseError, match="豆包"):
                mod.try_volcengine_ark("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.volcengine_ark as mod

        with pytest.raises(ValueError, match="Key"):
            mod.try_volcengine_ark("cat", 1024, 1024, 1, {}, lambda s: None)


# ── Stability AI（无内部重试，错误直接抛出）─────────────────────


class TestStabilityAi:
    MOD = "services.providers.stability_ai"
    CFG = {"stability_key": "sk-test"}

    def test_success_json_b64(self):
        import services.providers.stability_ai as mod

        resp = _resp(200, {"artifacts": [{"base64": PNG_B64}]})
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)):
            data, used = mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "StabilityAI" in used

    def test_success_direct_image(self):
        import services.providers.stability_ai as mod

        resp = _resp(200, content=PNG_BYTES, content_type="image/png")
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)):
            data, _ = mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401(self):
        import services.providers.stability_ai as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(401))):
            with pytest.raises(ValueError, match="Key"):
                mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_402_balance(self):
        import services.providers.stability_ai as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(402))):
            with pytest.raises(ValueError, match="余额"):
                mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_422_params(self):
        import services.providers.stability_ai as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(422, {"errors": ["bad"]}))):
            with pytest.raises(ValueError, match="参数错误"):
                mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_500(self):
        import services.providers.stability_ai as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(500))):
            with pytest.raises(ValueError, match="500"):
                mod.try_stability_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_img2img_mode(self):
        import services.providers.stability_ai as mod

        resp = _resp(200, {"artifacts": [{"base64": PNG_B64}]})
        sess = _fake_session(post=resp)
        cfg = {**self.CFG, "_ref_image": PNG_BYTES, "_ref_strength": 0.5}
        with patch(f"{self.MOD}._get_session", return_value=sess):
            data, used = mod.try_stability_ai("cat", 1024, 1024, 1, cfg, lambda s: None)
        assert data == PNG_BYTES and "img2img" in used


# ── Replicate FLUX（提交 + 轮询）───────────────────────────────


class TestReplicate:
    MOD = "services.providers.replicate_flux"
    CFG = {"replicate_key": "rk-test"}

    def test_success_data_uri(self):
        import services.providers.replicate_flux as mod

        out = [f"data:image/png;base64,{PNG_B64}"]
        resp = _resp(200, {"id": "p1", "status": "succeeded", "output": out})
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)):
            data, used = mod.try_replicate("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "Replicate" in used

    def test_poll_success(self):
        import services.providers.replicate_flux as mod

        submit = _resp(200, {"id": "pred12345678", "status": "starting"})
        poll = _resp(200, {"id": "pred12345678", "status": "succeeded", "output": [f"data:image/png;base64,{PNG_B64}"]})
        sess = _fake_session(post=submit, get=poll)
        # 轮询间隔由 _net.wait_before_retry 等待：睡眠发生在 _net 的 time 上
        with patch(f"{self.MOD}._get_session", return_value=sess), patch("time.sleep"):
            data, _ = mod.try_replicate("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401(self):
        import services.providers.replicate_flux as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(401))):
            with pytest.raises(ValueError, match="Token"):
                mod.try_replicate("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_failed_status(self):
        import services.providers.replicate_flux as mod

        submit = _resp(200, {"id": "pred12345678", "status": "starting"})
        poll = _resp(200, {"status": "failed", "error": "NSFW"})
        sess = _fake_session(post=submit, get=poll)
        with patch(f"{self.MOD}._get_session", return_value=sess), patch("time.sleep"):
            with pytest.raises(ValueError, match="任务失败"):
                mod.try_replicate("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.replicate_flux as mod

        with pytest.raises(ValueError, match="Token"):
            mod.try_replicate("cat", 1024, 1024, 1, {}, lambda s: None)


# ── DashScope 通义万相（wan2.7 / 2.6 同步，wan2.5-t2i-preview 异步）──────


class TestDashscope:
    MOD = "services.providers.dashscope_qwen"
    CFG = {"dashscope_key": "sk-ali-test"}

    def test_success_flow(self):
        """wan2.5-t2i-preview（旧异步协议）：提交 + 轮询 + 下载；尺寸与张数按官方约束下发"""
        import services.providers.dashscope_qwen as mod

        cfg = {**self.CFG, "dashscope_model": "wan2.5-t2i-preview"}
        submit = _resp(200, {"output": {"task_id": "task-1"}})
        poll = _resp(
            200, {"output": {"task_status": "SUCCEEDED", "results": [{"url": "https://cdn.example.com/a.png"}]}}
        )
        sess = _fake_session(post=submit, get=poll)
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, used = mod.try_dashscope_qwen("cat", 2560, 1440, 1, cfg, lambda s: None)
        assert data == PNG_BYTES and "DashScope" in used
        assert used == "DashScope/wan2.5-t2i-preview"  # 标注实际模型而非旧 Qwen 名称
        assert sess.post.call_args.args[0].endswith("/text2image/image-synthesis")
        assert sess.post.call_args.kwargs["json"]["parameters"] == {
            "size": "1920*1080",  # 2560×1440 超出总像素上限 1440²：等比缩小，仍是 16:9
            "n": 1,  # 官方默认 4 张且按张计费
            "seed": 1,
            "watermark": False,
            "prompt_extend": False,  # 默认开启；改写可能触发审核误报
        }

    def test_401(self):
        import services.providers.dashscope_qwen as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(401))):
            with pytest.raises(ValueError, match="Key 无效"):
                mod.try_dashscope_qwen("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_submit_500(self):
        import services.providers.dashscope_qwen as mod

        cfg = {**self.CFG, "dashscope_model": "wan2.5-t2i-preview"}
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(500))):
            with pytest.raises(ValueError, match="提交失败"):
                mod.try_dashscope_qwen("cat", 1024, 1024, 1, cfg, lambda s: None)

    def test_sync_wan26_shape(self):
        """wan2.6（同步协议）：multimodal 端点 + messages 结构 + 关闭 prompt_extend"""
        import services.providers.dashscope_qwen as mod

        sync = _resp(
            200,
            {
                "output": {
                    "choices": [{"message": {"content": [{"type": "image", "image": "https://cdn.example.com/a.png"}]}}]
                }
            },
        )
        sess = _fake_session(post=sync)
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES) as img,
        ):
            data, used = mod.try_dashscope_qwen(
                "cat", 1280, 1280, 1, {**self.CFG, "dashscope_model": "wan2.6-t2i"}, lambda s: None
            )
        assert data == PNG_BYTES and "DashScope" in used
        assert used == "DashScope/wan2.6-t2i"
        body = sess.post.call_args.kwargs["json"]
        assert body["model"] == "wan2.6-t2i"
        assert body["input"]["messages"][0]["content"][0]["text"] == "cat"
        assert body["parameters"]["size"] == "1280*1280"
        assert body["parameters"]["prompt_extend"] is False
        img.assert_called_once()

    def test_sync_malformed_response_is_invalid_response(self):
        """畸形同步响应（choices 非数组）按契约归为 invalid_response。"""
        import services.providers.dashscope_qwen as mod

        sync = _resp(200, {"output": {"choices": "not-a-list"}})
        sess = _fake_session(post=sync)
        with patch(f"{self.MOD}._get_session", return_value=sess):
            with pytest.raises(ProviderInvalidResponseError):
                mod.try_dashscope_qwen("cat", 1280, 1280, 1, self.CFG, lambda s: None)

    def test_task_failed(self):
        import services.providers.dashscope_qwen as mod

        cfg = {**self.CFG, "dashscope_model": "wan2.5-t2i-preview"}
        submit = _resp(200, {"output": {"task_id": "task-1"}})
        poll = _resp(200, {"output": {"task_status": "FAILED", "message": "content policy"}})
        sess = _fake_session(post=submit, get=poll)
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ValueError, match="任务失败"):
                mod.try_dashscope_qwen("cat", 1024, 1024, 1, cfg, lambda s: None)

    def test_missing_key(self):
        import services.providers.dashscope_qwen as mod

        with pytest.raises(ValueError, match="DashScope"):
            mod.try_dashscope_qwen("cat", 1024, 1024, 1, {}, lambda s: None)


class TestDashscopeWan27:
    """wan2.7-image / wan2.7-image-pro：同步协议，size 按官方约束给自由尺寸。"""

    MOD = "services.providers.dashscope_qwen"
    CFG = {"dashscope_key": "sk-ali-test"}
    SYNC = {
        "output": {"choices": [{"message": {"content": [{"type": "image", "image": "https://cdn.example.com/a.png"}]}}]}
    }
    # 官方约束：(总像素下限的边长, 总像素上限的边长, 宽高比上限)
    BOUNDS = {
        "wan2.7-image": (768, 2048, 8),
        "wan2.7-image-pro": (768, 4096, 8),
        "wan2.6-t2i": (1280, 1440, 4),
        "wan2.5-t2i-preview": (1280, 1440, 4),
    }

    def _post(self, cfg, w=1920, h=1080, seed=7):
        import services.providers.dashscope_qwen as mod

        sess = _fake_session(post=_resp(200, self.SYNC))
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            out = mod.try_dashscope_qwen("cat", w, h, seed, cfg, lambda s: None)
        return sess.post.call_args, out

    def test_default_is_wan27_with_the_requested_size(self):
        call, (data, used) = self._post(self.CFG)
        assert data == PNG_BYTES and used == "DashScope/wan2.7-image"
        assert call.args[0].endswith("/multimodal-generation/generation")
        body = call.kwargs["json"]
        assert body["model"] == "wan2.7-image"
        assert body["input"]["messages"][0]["content"][0]["text"] == "cat"
        # wan2.7 的官方参数表里没有 prompt_extend：不下发
        assert body["parameters"] == {"size": "1920*1080", "n": 1, "watermark": False, "seed": 7}

    @pytest.mark.parametrize(
        ("model", "w", "h", "size"),
        [
            ("wan2.7-image", 4096, 4096, "2048*2048"),  # 标准版上限 2048²
            ("wan2.7-image-pro", 4096, 4096, "4096*4096"),  # 旗舰版文生图上限 4096²
            ("wan2.7-image", 512, 512, "768*768"),  # 低于下限 768²：等比放大
            ("wan2.7-image-pro", 8192, 4096, "5792*2896"),  # 超出上限：等比缩小，仍是 2:1
            ("wan2.7-image", 8000, 1, "2173*272"),  # 宽高比越界：压回 8:1 以内
            ("wan2.6-t2i", 2560, 1440, "1920*1080"),  # 2.6 同样支持约束内的自由尺寸
            ("wan2.6-t2i", 1024, 8192, "720*2880"),  # 2.6 的宽高比上限是 4:1
            ("wan2.6-t2i", 768, 2700, "768*2700"),  # 官方示例尺寸原样下发
        ],
    )
    def test_size_follows_the_official_pixel_budget(self, model, w, h, size):
        call, (data, used) = self._post({**self.CFG, "dashscope_model": model}, w, h)
        assert data == PNG_BYTES and used == f"DashScope/{model}"
        assert call.kwargs["json"]["model"] == model
        assert call.kwargs["json"]["parameters"]["size"] == size

    @pytest.mark.parametrize("model", ["wan2.5-t2i-preview", "wan2.6-t2i", "wan2.7-image", "wan2.7-image-pro"])
    def test_extreme_requests_stay_inside_the_official_budget(self, model):
        """宽高比与总像素同时越界时，先压比例再缩放，结果仍落在官方区间内。"""
        from services.providers.dashscope_qwen import _fit_size

        lo, hi, ratio = self.BOUNDS[model]
        for w in (1, 7, 64, 511, 1024, 1440, 2048, 4096, 8000, 8192):
            for h in (1, 7, 64, 511, 1024, 1440, 2048, 4096, 8000, 8192):
                sw, sh = (int(v) for v in _fit_size(model, w, h).split("*"))
                assert lo * lo <= sw * sh <= hi * hi, (w, h)
                assert max(sw, sh) <= min(sw, sh) * ratio, (w, h)


# ── MiniMax ────────────────────────────────────────────────────


class TestMiniMax:
    MOD = "services.providers.minimax_image"
    CFG = {"minimax_key": "mm-test"}

    def test_success_url(self):
        """H3 契约：data[].url → safe_get_image 下载"""
        import services.providers.minimax_image as mod

        resp = _resp(200, {"data": [{"url": "https://cdn.example.com/a.jpg"}]})
        with (
            patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, used = mod.try_minimax_image("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "MiniMax" in used

    def test_success_b64_json(self):
        import services.providers.minimax_image as mod

        resp = _resp(200, {"data": [{"b64_json": PNG_B64}]})
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)):
            data, used = mod.try_minimax_image("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "MiniMax" in used

    def test_429_then_success(self):
        import services.providers.minimax_image as mod

        ok = _resp(200, {"data": [{"url": "https://cdn.example.com/a.jpg"}]})
        sess = MagicMock()
        sess.post.side_effect = [_resp(429), ok]
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, _ = mod.try_minimax_image("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_item_error_raises_invalid_response(self):
        """HTTP 200 但单项 error（内容安全拒绝）→ 类型化无效响应"""
        import services.providers.minimax_image as mod

        resp = _resp(200, {"data": [{"error": {"code": "1027", "message": "content safety"}}]})
        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=resp)):
            with pytest.raises(ProviderInvalidResponseError, match="content safety"):
                mod.try_minimax_image("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.minimax_image as mod

        with pytest.raises(ValueError, match="Key"):
            mod.try_minimax_image("cat", 1024, 1024, 1, {}, lambda s: None)


class TestMiniMaxEdits:
    """H3 编辑端点契约（2026-11-26 对照官方 API 参考接入）。"""

    MOD = "services.providers.minimax_image"
    CFG = {"minimax_key": "mm-test", "_ref_image": PNG_BYTES}

    def _ok(self):
        return _resp(200, {"data": [{"url": "https://cdn.example.com/a.png", "revised_prompt": "better prompt"}]})

    def test_edit_payload_uses_data_uri_and_auto_size(self):
        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.return_value = self._ok()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
            patch.object(mod.time, "sleep"),
        ):
            data, used = mod.try_minimax_image("replace background", 1024, 1024, 1, self.CFG, lambda s: None)

        assert data == PNG_BYTES
        assert used.endswith("-edit")
        url = sess.post.call_args.args[0]
        payload = sess.post.call_args.kwargs["json"]
        assert url.endswith("/v1/images/edits")
        assert payload["size"] == "auto"
        assert payload["aspect_ratio"] == "1:1"
        assert payload["area"] == "1K"
        assert payload["images"][0]["image_url"].startswith("data:image/png;base64,")

    def test_edit_timeout_is_not_retried(self):
        """官方声明编辑端点非幂等：超时重试会重复计费。"""
        import requests

        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.side_effect = requests.Timeout("stuck")
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderTransientError) as excinfo:
                mod.try_minimax_image("x", 1024, 1024, 1, self.CFG, lambda s: None)

        assert excinfo.value.retryable is False
        assert sess.post.call_count == 1

    def test_edit_5xx_is_not_retried(self):
        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.return_value = _resp(500, content=b"server error")
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderTransientError) as excinfo:
                mod.try_minimax_image("x", 1024, 1024, 1, self.CFG, lambda s: None)

        assert excinfo.value.retryable is False
        assert sess.post.call_count == 1

    def test_edit_download_timeout_is_not_retried(self):
        """生成已计费：图片下载阶段的瞬态失败不得重试整笔编辑请求。"""
        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.return_value = self._ok()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", side_effect=ProviderTransientError("Download timeout")),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderTransientError) as excinfo:
                mod.try_minimax_image("x", 1024, 1024, 1, self.CFG, lambda s: None)

        assert excinfo.value.retryable is False
        assert sess.post.call_count == 1

    def test_edit_malformed_response_is_invalid_not_retried(self):
        """非 dict 响应不应变成可重试的瞬态错误。"""
        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, ["not", "a", "dict"])
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderInvalidResponseError) as excinfo:
                mod.try_minimax_image("x", 1024, 1024, 1, self.CFG, lambda s: None)

        assert excinfo.value.retryable is False
        assert sess.post.call_count == 1

    def test_edit_unsupported_format_converted_to_png(self):
        import io as _io

        from PIL import Image

        import services.providers.minimax_image as mod

        buf = _io.BytesIO()
        Image.new("RGB", (16, 16), "red").save(buf, format="BMP")
        cfg = {"minimax_key": "mm-test", "_ref_image": buf.getvalue()}

        sess = MagicMock()
        sess.post.return_value = self._ok()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
            patch.object(mod.time, "sleep"),
        ):
            mod.try_minimax_image("x", 1024, 1024, 1, cfg, lambda s: None)

        image_url = sess.post.call_args.kwargs["json"]["images"][0]["image_url"]
        assert image_url.startswith("data:image/png;base64,")

    def test_edit_auth_error(self):
        import services.providers.minimax_image as mod

        sess = MagicMock()
        sess.post.return_value = _resp(401, content=b"unauthorized")
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderAuthError):
                mod.try_minimax_image("x", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_ref_data_uri_webp_passthrough(self):
        import io as _io

        from PIL import Image

        import services.providers.minimax_image as mod

        buf = _io.BytesIO()
        Image.new("RGB", (8, 8), "blue").save(buf, format="WEBP")
        uri = mod._ref_data_uri(buf.getvalue())
        assert uri.startswith("data:image/webp;base64,")

    def test_ref_data_uri_rejects_oversize(self):
        import services.providers.minimax_image as mod

        with patch.object(mod, "_MAX_REF_BYTES", 8):
            with pytest.raises(ProviderConfigError, match="过大"):
                mod._ref_data_uri(PNG_BYTES)

    def test_ref_data_uri_rejects_non_image(self):
        import services.providers.minimax_image as mod

        with pytest.raises(ProviderConfigError, match="转码失败"):
            mod._ref_data_uri(b"definitely-not-an-image")


# ── Gemini Nano Banana Pro ─────────────────────────────────────


class TestNanoBananaPro:
    MOD = "services.providers.gemini_nano_banana_pro"
    CFG = {"gemini_key": "gk-test"}

    def _ok_resp(self):
        payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "here you go"},
                            {"inlineData": {"mimeType": "image/png", "data": PNG_B64}},
                        ]
                    }
                }
            ]
        }
        return _resp(200, payload)

    def test_success(self):
        import services.providers.gemini_nano_banana_pro as mod

        with patch(f"{self.MOD}._get_session", return_value=_fake_session(post=self._ok_resp())):
            data, used = mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "Nano-Banana-Pro" in used

    def test_429_then_success(self):
        import services.providers.gemini_nano_banana_pro as mod

        sess = MagicMock()
        sess.post.side_effect = [_resp(429), self._ok_resp()]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_http_error_retries_then_runtime(self):
        import services.providers.gemini_nano_banana_pro as mod

        with (
            patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(500))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderTransientError):
                mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_no_candidates(self):
        import services.providers.gemini_nano_banana_pro as mod

        with (
            patch(f"{self.MOD}._get_session", return_value=_fake_session(post=_resp(200, {"candidates": []}))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderInvalidResponseError):
                mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_img2img_inline_data(self):
        import services.providers.gemini_nano_banana_pro as mod

        sess = _fake_session(post=self._ok_resp())
        cfg = {**self.CFG, "_ref_image": PNG_BYTES}
        with patch(f"{self.MOD}._get_session", return_value=sess):
            data, _ = mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, cfg, lambda s: None)
        assert data == PNG_BYTES
        sent = sess.post.call_args.kwargs["json"]
        assert sent["contents"][0]["parts"][1]["inline_data"]["data"] == PNG_B64

    def test_missing_key(self):
        import services.providers.gemini_nano_banana_pro as mod

        with pytest.raises(ValueError, match="Gemini"):
            mod.try_gemini_nano_banana_pro("cat", 1024, 1024, 1, {}, lambda s: None)
