"""
tests/test_new_providers.py — 新增模型接口测试

覆盖 volcengine_ark、GPT-Image 2/2.5、Gemini Nano Banana 版本选择
"""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch

import pytest

from config.model_catalog import (
    ARK_IMAGE_DEFAULT,
    ARK_IMAGE_NAMES,
    ARK_IMAGE_MODELS,
    ARK_SEEDREAM_50_FLASH,
    ARK_SEEDREAM_50_PRO,
    ARK_SEEDREAM_55_T2I,
    GPT_IMAGE_DEFAULT,
    GPT_IMAGE_NAMES,
    GPT_IMAGE_MODELS,
    GPT_IMAGE_25_FLARE,
    GPT_IMAGE_25_SUNBURST,
    GPT_IMAGE_26_FLARE,
    GPT_IMAGE_26_SUNBURST,
    GEMINI_IMAGE_DEFAULT,
    GEMINI_IMAGE_MODELS,
    GEMINI_NB_3,
    GEMINI_NB_21,
    GEMINI_NB_V2,
    GEMINI_NB_V2_LITE,
    GEMINI_NB_PRO,
)


# ── 模型目录测试 ─────────────────────────────────────────────────────────────


class TestModelCatalog:
    """验证 model_catalog 常量完整性"""

    def test_gpt_image_models_complete(self):
        """GPT-Image 目录应为 2.5 / 2.6 的四个 Flare·Sunburst 型号（旧型号已移除）"""
        assert GPT_IMAGE_25_FLARE in GPT_IMAGE_MODELS
        assert GPT_IMAGE_25_SUNBURST in GPT_IMAGE_MODELS
        assert GPT_IMAGE_26_FLARE in GPT_IMAGE_MODELS
        assert GPT_IMAGE_26_SUNBURST in GPT_IMAGE_MODELS
        assert len(GPT_IMAGE_MODELS) == 4

    def test_gpt_image_retired_models_removed(self):
        """已关停的 gpt-image-1 系与 2027-02-10 关停的 gpt-image-2 不得再出现在目录"""
        assert "gpt-image-1" not in GPT_IMAGE_MODELS
        assert "gpt-image-1-mini" not in GPT_IMAGE_MODELS
        assert "gpt-image-1.5" not in GPT_IMAGE_MODELS
        assert "gpt-image-2" not in GPT_IMAGE_MODELS

    def test_gpt_image_default_is_26_sunburst(self):
        """默认模型为官方弃用表列为 gpt-image-2 首选替代的 2.6 Sunburst"""
        assert GPT_IMAGE_DEFAULT == GPT_IMAGE_26_SUNBURST

    def test_gpt_image_names_complete(self):
        """所有 GPT-Image 型号都应有可读名称"""
        for model_id in GPT_IMAGE_MODELS:
            assert model_id in GPT_IMAGE_NAMES, f"{model_id} 缺少可读名称"
            assert len(GPT_IMAGE_NAMES[model_id]) > 0

    def test_gpt_image_26_present(self):
        """2026-11-04 发布的 2.6 系列应在目录中"""
        assert GPT_IMAGE_26_FLARE in GPT_IMAGE_MODELS
        assert GPT_IMAGE_26_SUNBURST in GPT_IMAGE_MODELS

    def test_gemini_models_complete(self):
        """Gemini Nano Banana 系列应包含 5 个在册型号（含 2026-12-08 发布的 Nano Banana 3）"""
        assert GEMINI_NB_3 in GEMINI_IMAGE_MODELS
        assert GEMINI_NB_21 in GEMINI_IMAGE_MODELS
        assert GEMINI_NB_V2 in GEMINI_IMAGE_MODELS
        assert GEMINI_NB_V2_LITE in GEMINI_IMAGE_MODELS
        assert GEMINI_NB_PRO in GEMINI_IMAGE_MODELS
        assert len(GEMINI_IMAGE_MODELS) == 5

    def test_gemini_retired_models_removed(self):
        """官方公告 2027-03-15 关停的 2.5-flash-image 与早已下线的 preview 不得再出现在目录"""
        retired = (
            "gemini-2.5-flash-image",
            "gemini-2.5-flash-image-preview",
            "gemini-3.1-flash-image-preview",
            "gemini-3-pro-image-preview",
        )
        assert not set(retired) & set(GEMINI_IMAGE_MODELS)

    def test_gemini_default_is_nb3(self):
        """默认 Gemini 模型应为最新旗舰 Nano Banana 3"""
        assert GEMINI_IMAGE_DEFAULT == GEMINI_NB_3

    def test_gemini_deprecated_marked(self):
        """在册型号官方均未公布关停日期，弃用标记应为空"""
        from config.model_catalog import GEMINI_IMAGE_DEPRECATED

        assert GEMINI_IMAGE_DEPRECATED == set()
        assert GEMINI_NB_V2 not in GEMINI_IMAGE_DEPRECATED

    def test_ark_models_complete(self):
        """豆包系列应为 5.x 三型号（2026-11-22 换代：5.5 默认 + 5.0 Pro/Flash）"""
        assert ARK_SEEDREAM_55_T2I == "doubao-seedream-5-5-261028"
        assert ARK_SEEDREAM_50_PRO == "doubao-seedream-5-0-pro-260628"
        assert ARK_SEEDREAM_50_FLASH == "doubao-seedream-5-0-flash-260915"
        assert ARK_IMAGE_MODELS == [ARK_SEEDREAM_55_T2I, ARK_SEEDREAM_50_PRO, ARK_SEEDREAM_50_FLASH]

    def test_ark_default_is_seedream_55(self):
        """默认豆包模型应为最新发布的 Seedream 5.5"""
        assert ARK_IMAGE_DEFAULT == ARK_SEEDREAM_55_T2I

    def test_ark_retired_ids_absent(self):
        """退役的 4.x/3.0/SeedEdit ID 不得留在目录"""
        from config.model_catalog import ARK_IMAGE_MODELS

        for retired in (
            "doubao-seedream-4-5-251128",
            "doubao-seedream-4-0-250828",
            "doubao-seedream-3-0-t2i",
            "doubao-seededit-3-0-i2i",
        ):
            assert retired not in ARK_IMAGE_MODELS

    def test_ark_all_models_native_i2i(self):
        """5.x 全系原生支持参考图编辑，无需旧 SeedEdit 通道"""
        from config.model_catalog import ARK_NATIVE_I2I_MODELS

        assert ARK_NATIVE_I2I_MODELS == set(ARK_IMAGE_MODELS)

    def test_ark_names_readable(self):
        """所有豆包型号都应有可读名称"""
        for model_id in ARK_IMAGE_MODELS:
            assert model_id in ARK_IMAGE_NAMES, f"{model_id} 缺少可读名称"


# ── volcengine_ark Provider 测试 ────────────────────────────────────────────


class TestVolcengineArkProvider:
    """测试火山引擎豆包 provider"""

    def test_provider_info(self):
        from services.providers.volcengine_ark import PROVIDER_INFO

        assert PROVIDER_INFO["id"] == "volcengine_ark"
        assert PROVIDER_INFO["config_key"] == "volcengine_key"
        assert PROVIDER_INFO["category"] == "commercial"

    def test_best_size_preserves_aspect_ratio(self):
        from services.providers.volcengine_ark import _best_size

        assert _best_size(1920, 1080) == "1280x720"
        assert _best_size(1024, 576) == "1280x720"
        assert _best_size(1024, 1024) == "1024x1024"

    def test_missing_key_raises_valueerror(self):
        from services.providers.volcengine_ark import try_volcengine_ark

        with pytest.raises(ValueError, match="火山引擎"):
            try_volcengine_ark("test", 64, 64, 42, {}, print)

    def test_missing_key_empty_raises_valueerror(self):
        from services.providers.volcengine_ark import try_volcengine_ark

        with pytest.raises(ValueError, match="火山引擎"):
            try_volcengine_ark("test", 64, 64, 42, {"volcengine_key": "  "}, print)

    @patch("services.providers.volcengine_ark._get_session")
    @patch("services.providers.volcengine_ark._safe_get_image")
    def test_text2image_success(self, mock_safe_get, mock_session):
        from services.providers.volcengine_ark import try_volcengine_ark

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"url": "https://example.com/img.png"}]}
        mock_session.return_value.post.return_value = mock_resp

        # 图片下载走 safe_get_image 安全通道（SSRF 校验），直接 mock 其返回
        mock_safe_get.return_value = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100

        cfg = {"volcengine_key": "test-key", "ark_model": ARK_SEEDREAM_55_T2I}
        data, name = try_volcengine_ark("a cat", 64, 64, 42, cfg, print)

        assert data == b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        assert "豆包" in name
        assert "Seedream 5.5" in name

    @patch("services.providers.volcengine_ark._get_session")
    @patch("services.providers.volcengine_ark._safe_get_image")
    def test_invalid_model_normalized(self, mock_safe_get, mock_session):
        """存量无效模型值（旧的 -t2i 后缀 ID）应归一化到目录默认"""
        from services.providers.volcengine_ark import try_volcengine_ark

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"url": "https://example.com/img.png"}]}
        mock_session.return_value.post.return_value = mock_resp
        mock_safe_get.return_value = b"\x89PNG" + b"\x00" * 50

        cfg = {"volcengine_key": "test-key", "ark_model": "doubao-seedream-4-0-t2i"}
        _, name = try_volcengine_ark("a cat", 64, 64, 42, cfg, print)
        assert "Seedream 5.5" in name  # 归一化到当前 5.5 默认

        sent_model = mock_session.return_value.post.call_args[1]["json"]["model"]
        assert sent_model == ARK_IMAGE_DEFAULT

    @patch("services.providers.volcengine_ark._get_session")
    def test_text2image_b64_response(self, mock_session):
        from services.providers.volcengine_ark import try_volcengine_ark

        img_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100).decode()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"b64_json": img_b64}]}
        mock_session.return_value.post.return_value = mock_resp

        cfg = {"volcengine_key": "test-key"}
        data, name = try_volcengine_ark("a cat", 64, 64, 42, cfg, print)

        assert data == b"\x89PNG\r\n\x1a\n" + b"\x00" * 100

    @patch("services.providers.volcengine_ark._get_session")
    def test_401_raises_auth_error(self, mock_session):
        from services.providers.volcengine_ark import try_volcengine_ark

        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_session.return_value.post.return_value = mock_resp

        cfg = {"volcengine_key": "bad-key"}
        with pytest.raises((ValueError, RuntimeError), match="无效或已过期"):
            try_volcengine_ark("a cat", 64, 64, 42, cfg, print)

    @patch("services.providers.volcengine_ark._get_session")
    def test_empty_data_raises_error(self, mock_session):
        from services.providers.volcengine_ark import try_volcengine_ark

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": []}
        mock_session.return_value.post.return_value = mock_resp

        cfg = {"volcengine_key": "test-key"}
        with pytest.raises((ValueError, RuntimeError), match="无图片"):
            try_volcengine_ark("a cat", 64, 64, 42, cfg, print)


# ── OpenAI GPT-Image 2.5 测试 ───────────────────────────────────────────────


class TestOpenAIGPTImage25:
    """测试 OpenAI GPT-Image 2.5 型号支持"""

    @patch("services.providers.openai_image._get_session")
    def test_gpt_image_25_26_any_size(self, mock_session):
        """GPT-Image 2.5 / 2.6 型号请求应带任意尺寸（自 gpt-image-2 起的家族规则）"""
        from services.providers.openai_image import _gpt2_size, try_openai_image

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"b64_json": base64.b64encode(b"img").decode()}]}
        mock_session.return_value.post.return_value = mock_resp

        for model in [GPT_IMAGE_25_FLARE, GPT_IMAGE_25_SUNBURST, GPT_IMAGE_26_FLARE, GPT_IMAGE_26_SUNBURST]:
            cfg = {"openai_key": "test-key", "gpt_image_model": model}
            try_openai_image("a cat", 512, 512, 42, cfg, lambda m: None)
            body = mock_session.return_value.post.call_args.kwargs.get("json") or {}
            assert body.get("model") == model
            assert body.get("size") == _gpt2_size(512, 512)

    @patch("services.providers.openai_image._get_session")
    def test_stale_gpt_image_1_normalized(self, mock_session):
        """存量旧型号配置值应归一化到默认（旧 ID 已关停/移除）"""
        from services.providers.openai_image import try_openai_image
        from config.model_catalog import GPT_IMAGE_DEFAULT

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"b64_json": base64.b64encode(b"img").decode()}]}
        mock_session.return_value.post.return_value = mock_resp

        for stale in ("gpt-image-1", "gpt-image-1-mini", "gpt-image-1.5", "gpt-image-2", "gpt-image-2-2026-04-21"):
            cfg = {"openai_key": "test-key", "gpt_image_model": stale}
            try_openai_image("a cat", 512, 512, 42, cfg, lambda m: None)
            body = mock_session.return_value.post.call_args.kwargs.get("json") or {}
            assert body.get("model") == GPT_IMAGE_DEFAULT

    @patch("services.providers.openai_image._get_session")
    def test_new_quality_tiers_are_forwarded(self, mock_session):
        """2.5 / 2.6 的 Flare·Sunburst 支持 xhigh 与 max，不得被回落成 auto。"""
        from services.providers.openai_image import try_openai_image

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"b64_json": base64.b64encode(b"img").decode()}]}
        mock_session.return_value.post.return_value = mock_resp

        for quality in ("xhigh", "max", "high", "low"):
            cfg = {"openai_key": "test-key", "gpt_image_quality": quality}
            try_openai_image("a cat", 512, 512, 42, cfg, lambda m: None)
            body = mock_session.return_value.post.call_args.kwargs.get("json") or {}
            assert body.get("quality") == quality
        # 目录外的脏值仍回落 auto，不把非法枚举发给 API
        cfg = {"openai_key": "test-key", "gpt_image_quality": "ultra"}
        try_openai_image("a cat", 512, 512, 42, cfg, lambda m: None)
        body = mock_session.return_value.post.call_args.kwargs.get("json") or {}
        assert body.get("quality") == "auto"


# ── Gemini Nano Banana 版本选择测试 ────────────────────────────────────────


class TestGeminiNanoBanana:
    """测试 Gemini Nano Banana 版本选择"""

    @staticmethod
    def _ok_response():
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(b"img").decode()}}]}}]
        }
        return mock_resp

    def _posted_url(self, mock_session, cfg, logs=None):
        from services.providers.gemini import try_gemini

        mock_session.return_value.post.return_value = self._ok_response()
        try_gemini("a cat", 64, 64, 42, cfg, logs.append if logs is not None else lambda m: None)
        return mock_session.return_value.post.call_args[0][0]

    @patch("services.providers.gemini._get_session")
    def test_default_model_is_nb3(self, mock_session):
        """默认应使用最新旗舰 Nano Banana 3"""
        assert "gemini-nano-banana-3" in self._posted_url(mock_session, {"gemini_key": "test-key"})

    @patch("services.providers.gemini._get_session")
    def test_nb3_model_selection(self, mock_session):
        """应支持显式选择 Nano Banana 3"""
        cfg = {"gemini_key": "test-key", "gemini_model": GEMINI_NB_3}
        assert "gemini-nano-banana-3" in self._posted_url(mock_session, cfg)

    @patch("services.providers.gemini._get_session")
    def test_retired_v1_normalizes_to_default(self, mock_session):
        """存量配置里的 v1（2027-03-15 关停）归一化到默认，并留日志说明"""
        logs = []
        cfg = {"gemini_key": "test-key", "gemini_model": "gemini-2.5-flash-image"}
        url = self._posted_url(mock_session, cfg, logs)
        assert "gemini-nano-banana-3" in url
        assert "gemini-2.5-flash-image" not in url
        assert any("gemini-2.5-flash-image" in line and "归一化" in line for line in logs)

    @patch("services.providers.gemini._get_session")
    def test_pro_model_selection(self, mock_session):
        """应支持选择 Pro 模型"""
        from services.providers.gemini import try_gemini

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(b"img").decode()}}]}}]
        }
        mock_session.return_value.post.return_value = mock_resp

        cfg = {"gemini_key": "test-key", "gemini_model": "gemini-3-pro-image"}
        try_gemini("a cat", 64, 64, 42, cfg, lambda m: None)

        call_args = mock_session.return_value.post.call_args
        url = call_args[0][0]
        assert "gemini-3-pro-image" in url


class TestDashscopeHonor:
    """通义万相：旧写法映射到官方 ID，目录外手改值归一化到默认。"""

    @staticmethod
    def _mock_session():
        """提交返回 task_id，轮询直接 SUCCEEDED 带图。"""
        sess = MagicMock()
        sess.post.return_value = MagicMock(status_code=200, json=lambda: {"output": {"task_id": "t1"}})
        sess.get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "output": {
                    "task_status": "SUCCEEDED",
                    "results": [{"url": "https://cdn.example.com/w.png"}],
                }
            },
        )
        return sess

    @patch("services.providers.dashscope_qwen._safe_get_image", return_value=b"\x89PNG" + b"\x00" * 50)
    @patch("services.providers.dashscope_qwen._get_session")
    def test_legacy_wan25_id_maps_to_the_official_preview_id(self, mock_session, _img):
        """存量配置里的 wan2.5-t2i 映射为官方 ID，仍走旧异步协议。"""
        from services.providers.dashscope_qwen import try_dashscope_qwen

        mock_session.return_value = self._mock_session()
        cfg = {"dashscope_key": "test-key", "dashscope_model": "wan2.5-t2i"}
        with patch("services.providers.dashscope_qwen.time.sleep"):
            try_dashscope_qwen("a cat", 1024, 1024, 42, cfg, lambda m: None)
        body = mock_session.return_value.post.call_args.kwargs["json"]
        assert body["model"] == "wan2.5-t2i-preview"
        assert body["parameters"]["size"] == "1280*1280"  # 1024² 低于总像素下限，等比放大
        assert body["parameters"]["n"] == 1  # 官方默认 4 张且按张计费

    @patch("services.providers.dashscope_qwen._safe_get_image", return_value=b"\x89PNG" + b"\x00" * 50)
    @patch("services.providers.dashscope_qwen._get_session")
    def test_retired_model_normalized(self, mock_session, _img):
        """已下线的 wan2.1 系归一化到目录默认 wan2.7-image 并走同步端点"""
        from config.model_catalog import DASHSCOPE_DEFAULT
        from services.providers.dashscope_qwen import try_dashscope_qwen

        sync_resp = MagicMock()
        sync_resp.status_code = 200
        sync_resp.json.return_value = {
            "output": {
                "choices": [{"message": {"content": [{"type": "image", "image": "https://cdn.example.com/a.png"}]}}]
            }
        }
        sess = MagicMock()
        sess.post.return_value = sync_resp
        mock_session.return_value = sess
        cfg = {"dashscope_key": "test-key", "dashscope_model": "wanx2.1-t2i-turbo"}
        try_dashscope_qwen("a cat", 1280, 1280, 42, cfg, lambda m: None)
        body = sess.post.call_args.kwargs["json"]
        assert body["model"] == DASHSCOPE_DEFAULT  # 归一化
        assert "messages" in body["input"]  # 同步协议的 messages 结构

    @patch("services.providers.dashscope_qwen._safe_get_image", return_value=b"\x89PNG" + b"\x00" * 50)
    @patch("services.providers.dashscope_qwen._get_session")
    def test_empty_falls_back_to_default(self, mock_session, _img):
        from config.model_catalog import DASHSCOPE_DEFAULT
        from services.providers.dashscope_qwen import try_dashscope_qwen

        sync_resp = MagicMock()
        sync_resp.status_code = 200
        sync_resp.json.return_value = {
            "output": {
                "choices": [{"message": {"content": [{"type": "image", "image": "https://cdn.example.com/a.png"}]}}]
            }
        }
        sess = MagicMock()
        sess.post.return_value = sync_resp
        mock_session.return_value = sess
        cfg = {"dashscope_key": "test-key", "dashscope_model": ""}
        try_dashscope_qwen("a cat", 1280, 1280, 42, cfg, lambda m: None)
        body = sess.post.call_args.kwargs["json"]
        assert body["model"] == DASHSCOPE_DEFAULT  # 默认 wan2.7-image，走同步端点


class TestOpenRouterNanoBanana3:
    """OpenRouter 默认模型为 Nano Banana 3，该模型不接受 seed"""

    @staticmethod
    def _posted_payload(cfg):
        from services.providers.openrouter import try_openrouter

        sess = MagicMock()
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"data": [{"b64_json": base64.b64encode(b"img").decode()}]}
        sess.post.return_value = resp
        with patch("services.providers.openrouter._get_session", return_value=sess), patch("time.sleep"):
            try_openrouter("a cat", 1024, 1024, 42, {"openrouter_key": "k", **cfg}, lambda _m: None)
        return sess.post.call_args.kwargs["json"]

    def test_default_model_is_nano_banana_3(self):
        payload = self._posted_payload({})
        assert payload["model"] == "google/gemini-nano-banana-3"

    def test_seed_withheld_from_nano_banana_3(self):
        assert "seed" not in self._posted_payload({})

    def test_seed_still_sent_for_models_that_accept_it(self):
        payload = self._posted_payload({"openrouter_model": "google/gemini-nano-banana-2.1"})
        assert payload["seed"] == 42


class TestSiliconFlowLayout:
    """硅基流动模型链只含官方现役模型，并按现行接口约束组装请求（2026-12-26 核对）"""

    RETIRED = ("FLUX.1-schnell", "FLUX.1-dev", "stable-diffusion-xl-base-1.0", "SDXL-Lightning", "sdxl-turbo")

    @staticmethod
    def _bodies(statuses, cfg=None):
        """按状态码序列依次应答，返回 (全部请求体, 链路耗尽时的异常)。"""
        import services.providers.siliconflow as mod

        sess = MagicMock()
        responses = []
        for status in statuses:
            resp = MagicMock(status_code=status)
            if status == 200:
                resp.json.return_value = {"images": [{"url": "https://img.example.com/a.png"}]}
            responses.append(resp)
        sess.post.side_effect = responses
        error = None
        try:
            with (
                patch(f"{mod.__name__}._get_session", return_value=sess),
                patch(f"{mod.__name__}._safe_get_image", return_value=b"png", create=True),
                patch("time.sleep"),
            ):
                mod.try_siliconflow("a cat", 1920, 1080, 7, {"sf_key": "sk", **(cfg or {})}, lambda _m: None)
        except mod.ProviderTransientError as exc:
            error = exc
        return [call.kwargs["json"] for call in sess.post.call_args_list], error

    def test_retired_models_absent_from_both_chains(self):
        from services.providers.siliconflow import SF_HQ_MODELS, SF_STD_MODELS

        for model_id, *_ in (*SF_STD_MODELS, *SF_HQ_MODELS):
            assert not any(retired in model_id for retired in self.RETIRED), model_id

    def test_standard_chain_is_kolors_then_z_image_turbo(self):
        bodies, error = self._bodies([400, 400])
        assert "全部模型均失败" in str(error)
        assert [body["model"] for body in bodies] == ["Kwai-Kolors/Kolors", "Tongyi-MAI/Z-Image-Turbo"]

    def test_hq_chain_order(self):
        bodies, error = self._bodies([400, 400, 400, 400], {"variant_hq": True})
        assert error is not None
        assert [body["model"] for body in bodies] == [
            "Qwen/Qwen-Image",
            "Tongyi-MAI/Z-Image",
            "OpenMOSS-Team/MOSS-Image",
            "Kwai-Kolors/Kolors",
        ]

    def test_kolors_payload_follows_current_api(self):
        bodies, error = self._bodies([200])
        assert error is None
        body = bodies[0]
        # 等比缩放且保持横图：1920x1080 → 1024x576
        assert body["image_size"] == "1024x576"
        assert body["num_inference_steps"] == 25
        assert body["guidance_scale"] == 5.0  # 老模型仍然吃 guidance_scale
        assert "batch_size" not in body  # 2026-09-30 起接口不再支持
        assert "negative_prompt" not in body  # 标准模式不下发负向提示词

    def test_z_image_turbo_gets_no_guidance(self):
        body, _ = self._bodies([400, 200])
        body = body[1]
        assert body["num_inference_steps"] == 8  # 蒸馏版 8 步出图
        assert "guidance_scale" not in body

    def test_hq_models_with_recommended_sizes_use_them(self):
        bodies, _ = self._bodies([400, 400, 400, 400], {"variant_hq": True})
        # 16:9 请求落到各自的推荐尺寸表里最接近的一项
        assert bodies[0]["image_size"] == "1664x928"  # Qwen-Image
        assert bodies[2]["image_size"] == "1344x768"  # MOSS-Image
        assert bodies[0]["num_inference_steps"] == 20
        assert "guidance_scale" not in bodies[0]
        # 负向提示词只随 guidance_scale 一起下发给仍吃它的 Kolors
        assert not any("negative_prompt" in body for body in bodies[:3])

    def test_hq_kolors_keeps_negative_prompt(self):
        bodies, _ = self._bodies([400, 400, 400, 200], {"variant_hq": True})
        assert bodies[3]["model"] == "Kwai-Kolors/Kolors"
        assert bodies[3]["negative_prompt"]
        assert bodies[3]["num_inference_steps"] == 30


# ── Pollinations：匿名 Classic 与带 Key 的 gen 接口 ─────────────────────────


class TestPollinationsChannels:
    """官方文档：匿名 Classic 只有一个模型（sana），每个 IP 至少间隔 45 秒；
    带 Key 走 gen.pollinations.ai（2026-12-26 核对，并实测响应头 x-model-used）"""

    KEY = "sk-fake-key-for-tests-only"

    @staticmethod
    def _image_response(status=200):
        resp = MagicMock(status_code=status)
        resp.headers = {"Content-Type": "image/jpeg"}
        resp.url = "https://image.pollinations.ai/prompt/a%20cat"
        return resp

    def _run(self, cfg, responses, calls):
        import services.providers.pollinations as mod

        sess_calls = calls

        def fake_get(url, params, headers=None):
            sess_calls.append({"url": url, "params": params, "headers": headers})
            return responses.pop(0)

        error = None
        data = None
        with (
            patch(f"{mod.__name__}._get_checked", side_effect=fake_get),
            patch(f"{mod.__name__}._validate_image_url", return_value=True),
            patch(f"{mod.__name__}._read_bounded", return_value=b"x" * 4096),
            patch("time.sleep"),
        ):
            try:
                data = mod.try_pollinations("a cat", 1920, 1080, 7, cfg, lambda _m: None)
            except Exception as exc:  # noqa: BLE001 - 断言由调用方按类型检查
                error = exc
        return data, error

    def test_anonymous_channel_is_single_model_sana(self):
        calls = []
        data, error = self._run({}, [self._image_response()], calls)
        assert error is None and data[1] == "Pollinations/sana"
        call = calls[0]
        assert call["url"].startswith("https://image.pollinations.ai/prompt/")
        assert call["headers"] is None  # 匿名通道不带 Authorization
        # 只传文档参数表里的 width / height / seed
        assert set(call["params"]) == {"width", "height", "seed"}
        # 出图压进 768×768 面积并保持横图比例
        assert call["params"]["width"] == 1024 and call["params"]["height"] == 576

    def test_anonymous_interval_matches_official_limit(self):
        from services.providers import pollinations as mod

        assert mod._CLASSIC_INTERVAL >= 45.0
        assert mod._CLASSIC_MODEL == "sana"

    def test_fit_area_keeps_ratio_and_area_cap(self):
        from services.providers.pollinations import _fit_area

        assert _fit_area(1024, 1024, 768) == (768, 768)
        assert _fit_area(512, 512, 768) == (512, 512)
        portrait = _fit_area(720, 1280, 768)
        assert portrait[0] < portrait[1] and portrait[0] * portrait[1] <= 768 * 768

    def test_anonymous_402_waits_for_retry_after_then_succeeds(self):
        limited = MagicMock(status_code=402)
        limited.headers = {"Retry-After": "30"}
        calls = []
        data, error = self._run({}, [limited, self._image_response()], calls)
        assert error is None and data
        assert len(calls) == 2

    def test_keyed_channel_uses_gen_api_with_bearer(self):
        calls = []
        data, error = self._run({"pollinations_key": self.KEY}, [self._image_response()], calls)
        assert error is None and data[1] == "Pollinations/z-image-turbo"
        call = calls[0]
        assert call["url"].startswith("https://gen.pollinations.ai/image/")
        assert call["headers"] == {"Authorization": f"Bearer {self.KEY}"}
        assert call["params"]["model"] == "tongyi-mai/z-image-turbo"
        assert "key" not in call["params"]  # Key 不进 URL
        # gen 接口自行缩放，尺寸沿用原来的长边 1280、64 对齐的上限（1080 → 704）
        assert call["params"]["width"] == 1280 and call["params"]["height"] == 704

    def test_keyed_hq_chain_prefers_flux2_klein(self):
        calls = []
        self._run({"pollinations_key": self.KEY, "variant_hq": True}, [self._image_response()], calls)
        assert calls[0]["params"]["model"] == "black-forest-labs/flux.2-klein-4b"

    def test_keyed_402_is_quota_not_rate_limit(self):
        from services.generation.errors import ProviderQuotaError

        limited = MagicMock(status_code=402)
        limited.headers = {"Retry-After": "10"}
        calls = []
        _, error = self._run({"pollinations_key": self.KEY}, [limited, limited, limited, limited], calls)
        assert isinstance(error, ProviderQuotaError)
        assert len(calls) == 1  # 余额不足不重试

    def test_keyed_401_names_the_key_console(self):
        from services.generation.errors import ProviderAuthError

        denied = MagicMock(status_code=401)
        denied.headers = {}
        _, error = self._run({"pollinations_key": self.KEY}, [denied], [])
        assert isinstance(error, ProviderAuthError)
        assert "enter.pollinations.ai" in str(error)

    def test_authorization_header_is_not_forwarded_to_redirect_targets(self):
        import services.providers.pollinations as mod

        redirect = MagicMock(status_code=302)
        redirect.headers = {"Location": "https://cdn.example.com/a.jpeg"}
        final = self._image_response()
        with patch(f"{mod.__name__}._secure_get", side_effect=[redirect, final]) as secure:
            mod._get_checked("https://gen.pollinations.ai/image/a", {"model": "m"}, {"Authorization": "Bearer k"})
        first, second = secure.call_args_list
        assert first.kwargs["headers"] == {"Authorization": "Bearer k"}
        assert second.kwargs["headers"] is None
        assert second.args[1] == "https://cdn.example.com/a.jpeg"


# ── Cloudflare：FLUX.2 系走 multipart 表单 ──────────────────────────────────


class TestCloudflareFlux2:
    """官方 changelog / 模型页：SDXL 系 2026-11-20 起下线（HTTP 410）；FLUX.2 系
    走 multipart 表单且 Klein 步数固定；FLUX.1-schnell 只接受 prompt / steps"""

    CFG = {"cf_account_id": "acc", "cf_api_token": "tok"}
    PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 2048

    @classmethod
    def _ok(cls):
        resp = MagicMock(status_code=200)
        resp.headers = {"Content-Type": "application/json"}
        resp.json.return_value = {"success": True, "result": {"image": base64.b64encode(cls.PNG).decode()}}
        return resp

    @staticmethod
    def _status(code):
        resp = MagicMock(status_code=code)
        resp.headers = {"Content-Type": "application/json"}
        return resp

    def _run(self, responses, w=1920, h=1080, hq=False):
        import services.providers.cloudflare_ai as mod

        sess = MagicMock()
        sess.post.side_effect = responses
        with (
            patch(f"{mod.__name__}._get_session", return_value=sess),
            patch(f"{mod.__name__}._wait"),
            patch("time.sleep"),
        ):
            data = mod.try_cloudflare_ai("a cat", w, h, 7, {**self.CFG, "variant_hq": hq}, lambda _m: None)
        return data, sess

    def test_standard_chain_starts_with_klein_4b_as_multipart_form(self):
        data, sess = self._run([self._ok()])
        assert data == (self.PNG, "Cloudflare/flux-2-klein-4b")
        call = sess.post.call_args
        assert call.args[0].endswith("/ai/run/@cf/black-forest-labs/flux-2-klein-4b")
        form = call.kwargs["files"]
        assert set(form) == {"prompt", "width", "height", "seed"}
        assert form["prompt"] == (None, "a cat")
        assert form["seed"] == (None, "7")
        # multipart 的 Content-Type 由 requests 填 boundary，不能再手写 JSON 头
        assert "Content-Type" not in call.kwargs["headers"]
        assert call.kwargs["headers"]["Authorization"] == "Bearer tok"
        assert "json" not in call.kwargs

    def test_form_size_stays_within_one_megapixel_and_api_range(self):
        from services.providers.cloudflare_ai import _form_size

        width, height = _form_size(1920, 1080)
        assert 1.7 <= width / height <= 1.85  # 横图仍是横图
        for w, h in [
            (512, 512),
            (768, 768),
            (1024, 1024),
            (1024, 576),
            (1280, 720),
            (1920, 1080),
            (576, 1024),
            (720, 1280),
            (768, 1024),
            (3840, 640),
            (640, 3840),
        ]:
            fw, fh = _form_size(w, h)
            assert 256 <= fw <= 1920 and 256 <= fh <= 1920, (w, h, fw, fh)
            assert fw * fh <= 1024 * 1024, (w, h, fw, fh)
            assert fw % 16 == 0 and fh % 16 == 0
            assert (fw >= fh) == (w >= h)
        # 小图不放大：不足 1 MP 也按 1 MP 计费，但用户要的尺寸照给
        assert _form_size(512, 512) == (512, 512)

    def test_flux1_schnell_fallback_sends_only_prompt_and_steps(self):
        data, sess = self._run([self._status(400), self._ok()])
        assert data[1] == "Cloudflare/flux-1-schnell"
        call = sess.post.call_args
        assert call.kwargs["json"] == {"prompt": "a cat", "steps": 8}
        assert "files" not in call.kwargs
        assert call.kwargs["headers"]["Content-Type"] == "application/json"

    def test_hq_chain_runs_klein9b_then_flux2_dev_then_klein4b(self):
        data, sess = self._run([self._status(500), self._status(500), self._ok()], hq=True)
        assert data[1] == "Cloudflare/flux-2-klein-4b"
        calls = sess.post.call_args_list
        assert [c.args[0].rsplit("/", 1)[-1] for c in calls] == ["flux-2-klein-9b", "flux-2-dev", "flux-2-klein-4b"]
        # FLUX.2-dev 的步数取官方示例；Klein 步数固定，不下发 steps
        assert calls[1].kwargs["files"]["steps"] == (None, "25")
        assert "steps" not in calls[0].kwargs["files"]

    def test_retired_model_gone_moves_to_the_next_one(self):
        data, sess = self._run([self._status(410), self._ok()])
        assert data[1] == "Cloudflare/flux-1-schnell"
        assert sess.post.call_count == 2

    def test_sdxl_models_are_retired(self):
        import services.providers.cloudflare_ai as mod

        paths = [model[0] for model in mod._CF_MODELS + mod._CF_HQ_MODELS]
        assert not [path for path in paths if "stable-diffusion" in path]
        assert all(path.startswith("@cf/black-forest-labs/") for path in paths)

    def test_form_fields_serialize_as_plain_multipart_fields(self):
        import requests as http

        _data, sess = self._run([self._ok()])
        call = sess.post.call_args
        prepared = http.Request("POST", call.args[0], files=call.kwargs["files"]).prepare()
        assert prepared.headers["Content-Type"].startswith("multipart/form-data; boundary=")
        body = prepared.body
        # 与官方 curl --form 一致：字段不带 filename，也不夹带 JSON 头
        assert b'name="prompt"' in body and b'name="width"' in body and b'name="seed"' in body
        assert b"filename=" not in body
        assert b"application/json" not in body


# ── Provider 注册表测试 ─────────────────────────────────────────────────────


class TestProviderRegistry:
    """验证新 provider 正确注册"""

    def test_volcengine_in_all_providers(self):
        from services.providers import ALL_PROVIDERS, COMMERCIAL_PROVIDERS

        assert "volcengine_ark" in ALL_PROVIDERS
        assert "volcengine_ark" in COMMERCIAL_PROVIDERS

    def test_openai_image_in_paid_providers(self):
        from services.providers import PAID_PROVIDERS

        assert "openai_image" in PAID_PROVIDERS

    def test_gemini_in_free_providers(self):
        from services.providers import FREE_PROVIDERS

        assert "gemini" in FREE_PROVIDERS
