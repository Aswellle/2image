"""
tests/test_provider_contract2.py — Provider 契约测试 harness（第二批）
─────────────────────────────────────────────────────────────────────
覆盖剩余低覆盖率 provider：fal_flux / stablehorde / huggingface /
modelslab / segmind / xai_grok。全部 mock HTTP，绝不打公网 API。
"""

import base64
from unittest.mock import MagicMock, patch

import pytest
import requests

from services.generation.errors import ProviderQuotaError

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-data" * 100  # ≥1024B，满足 provider 的最小尺寸校验
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def _resp(status=200, json_data=None, content=b"", content_type="application/json", headers=None):
    m = MagicMock()
    m.status_code = status
    m.headers = headers if headers is not None else {"Content-Type": content_type}
    if json_data is not None:
        m.json.return_value = json_data
    else:
        m.json.side_effect = ValueError("no json")
    m.content = content
    # 支持流式读取（read_bounded 走 iter_content）
    m.iter_content.return_value = iter([content]) if content else iter([])
    m.raise_for_status.return_value = None
    return m


# ── fal.ai FLUX（队列提交 + 轮询）──────────────────────────────


class TestFalFlux:
    MOD = "services.providers.fal_flux"
    CFG = {"fal_key": "fk-test"}

    def test_success_t2i(self):
        import services.providers.fal_flux as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"request_id": "rid1234567890"})
        sess.get.side_effect = [
            _resp(200, {"status": "COMPLETED"}),
            _resp(200, {"images": [{"url": "https://cdn.example.com/f.png"}]}),
        ]
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, used = mod.try_fal_flux("cat", 1024, 1024, 1, {**self.CFG, "fal_model": "flux-2-pro"}, lambda s: None)
        assert data == PNG_BYTES and "FLUX.2-Pro" in used
        assert "fal-ai/flux-2-pro" in sess.post.call_args.args[0]
        body = sess.post.call_args.kwargs["json"]
        assert body["image_size"] == {"width": 1024, "height": 1024}
        assert body["seed"] == 1

    def _run_t2i(self, cfg, w=1024, h=1024):
        import services.providers.fal_flux as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"request_id": "rid1234567890"})
        sess.get.side_effect = [
            _resp(200, {"status": "COMPLETED"}),
            _resp(200, {"images": [{"url": "https://cdn.example.com/f.png"}]}),
        ]
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            out = mod.try_fal_flux("cat", w, h, 1, cfg, lambda s: None)
        return sess, out

    def test_default_is_flux31_with_aspect_and_resolution_tier(self):
        """官方 queue OpenAPI：FLUX 3.1 只有比例预设与分辨率档位，没有 seed 与精确宽高。"""
        sess, (_, used) = self._run_t2i(self.CFG, 1920, 1080)
        assert "blackforestlabs/flux-3.1/text-to-image" in sess.post.call_args.args[0]
        assert used == "fal.ai/FLUX-3.1"
        body = sess.post.call_args.kwargs["json"]
        assert body["aspect_ratio"] == "16:9" and body["resolution"] == "2k"
        assert "seed" not in body and "image_size" not in body and body["output_format"] == "png"
        _sess, _ = self._run_t2i(self.CFG, 720, 1280)
        body = _sess.post.call_args.kwargs["json"]
        assert body["aspect_ratio"] == "9:16" and body["resolution"] == "1k"

    def test_stale_model_normalized(self):
        sess, _ = self._run_t2i({**self.CFG, "fal_model": "flux-pro/v1.1-ultra"})
        assert "blackforestlabs/flux-3.1/text-to-image" in sess.post.call_args.args[0]

    def test_i2i_uses_img2img_queue(self):
        import services.providers.fal_flux as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"request_id": "rid1234567890"})
        sess.get.side_effect = [
            _resp(200, {"status": "COMPLETED"}),
            _resp(200, {"images": [{"url": "https://cdn.example.com/f.png"}]}),
        ]
        cfg = {**self.CFG, "_ref_image": PNG_BYTES, "fal_model": "flux-2-pro"}
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            mod.try_fal_flux("cat", 1024, 1024, 1, cfg, lambda s: None)
        assert "fal-ai/flux-2-pro/edit" in sess.post.call_args.args[0]
        body = sess.post.call_args.kwargs["json"]
        assert body["image_urls"] and body["image_urls"][0].startswith("data:image/png;base64,")

    def test_default_i2i_uses_flux31_edit_image(self):
        """官方 queue OpenAPI：edit-image 必填 prompt + image_urls，比例留空跟随首图。"""
        import services.providers.fal_flux as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"request_id": "rid1234567890"})
        sess.get.side_effect = [
            _resp(200, {"status": "COMPLETED"}),
            _resp(200, {"images": [{"url": "https://cdn.example.com/f.png"}]}),
        ]
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            _, used = mod.try_fal_flux("cat", 1920, 1080, 1, {**self.CFG, "_ref_image": PNG_BYTES}, lambda s: None)
        assert "blackforestlabs/flux-3.1/edit-image" in sess.post.call_args.args[0]
        assert used == "fal.ai/FLUX-3.1-edit"
        body = sess.post.call_args.kwargs["json"]
        assert body["image_urls"][0].startswith("data:image/png;base64,")
        assert body["resolution"] == "2k"
        assert "aspect_ratio" not in body and "seed" not in body

    def test_401(self):
        import services.providers.fal_flux as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(401)))):
            with pytest.raises(ValueError, match="Key 无效"):
                mod.try_fal_flux("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_429(self):
        import services.providers.fal_flux as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(429)))):
            with pytest.raises(ValueError, match="速率限制"):
                mod.try_fal_flux("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_poll_failed_status(self):
        import services.providers.fal_flux as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"request_id": "rid1234567890"})
        sess.get.return_value = _resp(200, {"status": "FAILED"})
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ValueError, match="任务失败"):
                mod.try_fal_flux("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.fal_flux as mod

        with pytest.raises(ValueError, match="fal.ai"):
            mod.try_fal_flux("cat", 1024, 1024, 1, {}, lambda s: None)


# ── Recraft V4.1（比例尺寸 + 仅 V3 带 curated style）────────────


class TestRecraftV41:
    MOD = "services.providers.recraft"
    CFG = {"recraft_key": "rk-test", "recraft_style": "realistic_image"}

    def _body(self, cfg, w=1920, h=1080, seed=5):
        import services.providers.recraft as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"data": [{"url": "https://cdn.example.com/r.png"}]})
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            out = mod.try_recraft("cat", w, h, seed, cfg, lambda s: None)
        return sess.post.call_args.kwargs["json"], out

    def test_default_v41_sends_ratio_size_and_no_curated_style(self):
        """官方：V4.1 不接受按名指定的 style；size 用 w:h 比例格式。"""
        body, (data, used) = self._body(self.CFG)
        assert data == PNG_BYTES and used == "Recraft/recraftv4_1"
        assert body["model"] == "recraftv4_1" and body["size"] == "16:9"
        assert body["random_seed"] == 5 and body["n"] == 1
        assert "style" not in body

    def test_flash_v2_is_offered_without_style(self):
        body, (_, used) = self._body({**self.CFG, "recraft_model": "recraftv4_1_flash_v2"}, 720, 1280)
        assert body["model"] == "recraftv4_1_flash_v2" and body["size"] == "9:16"
        assert "style" not in body and used == "Recraft/recraftv4_1_flash_v2"

    def test_v3_keeps_curated_style(self):
        cfg = {**self.CFG, "recraft_model": "recraftv3", "recraft_style": "digital_illustration"}
        body, (_, used) = self._body(cfg, 768, 1024)
        assert body["style"] == "digital_illustration" and body["size"] == "3:4"
        assert used == "Recraft/recraftv3-digital_illustration"

    def test_stale_model_normalized(self):
        body, (_, used) = self._body({**self.CFG, "recraft_model": "recraftv4"})
        assert body["model"] == "recraftv4_1" and used == "Recraft/recraftv4_1"


# ── Ideogram 4.6（v2 端点：quality + 精确尺寸）────────────────


class TestIdeogram46:
    MOD = "services.providers.ideogram"
    CFG = {"ideogram_key": "ik-test"}

    def _run(self, cfg, w=1920, h=1080, seed=7):
        import services.providers.ideogram as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"data": [{"url": "https://cdn.example.com/i.png", "is_image_safe": True}]})
        logs = []
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            out = mod.try_ideogram("cat", w, h, seed, cfg, logs.append)
        return sess, out, logs

    def test_uses_v2_endpoint_with_quality_and_exact_size(self):
        sess, (data, used), _logs = self._run(self.CFG)
        assert data == PNG_BYTES and used == "Ideogram/4.6"
        assert sess.post.call_args.args[0] == "https://api.ideogram.ai/v2/image/generate/ideogram-4-6"
        assert sess.post.call_args.kwargs["headers"] == {"Api-Key": "ik-test"}
        form = sess.post.call_args.kwargs["files"]
        assert form["prompt"] == (None, "cat") and form["seed"] == (None, "7")
        assert form["quality"] == (None, "medium")  # 官方默认档
        assert form["size"] == (None, "1920x1088")
        assert form["num_images"] == (None, "1")
        assert "rendering_speed" not in form and "model" not in form

    def test_size_follows_official_constraints(self):
        """官方约束：32 的倍数、各边 ≥256、宽高比 ≤6:1；面积封顶 2K 档。"""
        from services.providers.ideogram import _size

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
            (3840, 2160),
            (6000, 400),
        ]:
            cw, ch = (int(v) for v in _size(w, h).split("x"))
            assert cw % 32 == 0 and ch % 32 == 0, (w, h)
            assert cw >= 256 and ch >= 256
            assert cw * ch <= 2048 * 2048
            assert max(cw, ch) / min(cw, ch) <= 6
            assert (cw >= ch) == (w >= h)
        assert _size(512, 512) == "512x512"

    def test_quality_setting_and_legacy_speed_mapping(self):
        sess, _, _logs = self._run({**self.CFG, "ideogram_quality": "high"})
        assert sess.post.call_args.kwargs["files"]["quality"] == (None, "high")
        # 旧配置键 ideogram_rendering_speed 仍生效
        sess, _, _logs = self._run({**self.CFG, "ideogram_rendering_speed": "TURBO"})
        assert sess.post.call_args.kwargs["files"]["quality"] == (None, "low")
        # 目录外的脏值回落 medium 并写日志
        sess, _, logs = self._run({**self.CFG, "ideogram_quality": "ultra"})
        assert sess.post.call_args.kwargs["files"]["quality"] == (None, "medium")
        assert any("ultra" in line for line in logs)


# ── StableHorde（匿名提交 + 轮询 + R2 下载）────────────────────


class TestStableHorde:
    MOD = "services.providers.stablehorde"

    FLUX = "Flux.1-Schnell fp8 (Compact)"
    SDXL = "AlbedoBase XL 3.1"
    MODEL_STATUS = [
        {"name": FLUX, "count": 6},
        {"name": SDXL, "count": 6},
        {"name": "stable_diffusion", "count": 5},
    ]

    @staticmethod
    def _done():
        return _resp(200, {"done": True, "wait_time": 0})  # check

    @staticmethod
    def _status(model):
        return _resp(200, {"generations": [{"img": "https://r2.example.com/a.png", "model": model}]})

    @staticmethod
    def _sampler(params):
        return params["steps"], params["cfg_scale"], params["karras"], params["sampler_name"]

    def _run(self, sess):
        import services.providers.stablehorde as mod

        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            return mod.try_stablehorde("cat", 512, 512, 1, {}, lambda s: None)  # 空 key = 匿名

    def test_success_anonymous(self):
        """提交前查 /status/models：首选有 worker 的 FLUX.1-Schnell，按蒸馏模型的参数送。"""
        sess = MagicMock()
        sess.post.return_value = _resp(200, {"id": "job1234567890abcdef"})
        sess.get.side_effect = [
            _resp(200, self.MODEL_STATUS),
            self._done(),
            self._status(self.FLUX),
        ]
        data, used = self._run(sess)
        assert data == PNG_BYTES and used == f"StableHorde/{self.FLUX}"
        assert sess.get.call_args_list[0].args[0].endswith("/status/models")
        body = sess.post.call_args.kwargs["json"]
        assert body["models"] == [self.FLUX]
        params = body["params"]
        assert self._sampler(params) == (4, 1.0, False, "k_euler")
        assert params["width"] == 512 and params["height"] == 512 and params["n"] == 1

    def test_falls_back_to_sdxl_when_flux_has_no_worker(self):
        """FLUX 无人承接时退到下一个在线候选，采样参数跟着换回 SD 系。"""
        sess = MagicMock()
        sess.post.return_value = _resp(200, {"id": "job1234567890abcdef"})
        sess.get.side_effect = [
            _resp(200, [{"name": self.FLUX, "count": 0}] + self.MODEL_STATUS[1:]),
            self._done(),
            self._status(self.SDXL),
        ]
        _, used = self._run(sess)
        assert used == f"StableHorde/{self.SDXL}"
        assert self._sampler(sess.post.call_args.kwargs["json"]["params"]) == (20, 7.5, True, "k_dpmpp_2m")

    def test_model_status_failure_uses_stable_diffusion(self):
        """状态查询失败不能挡住生成：退回长期在线的 stable_diffusion。"""
        sess = MagicMock()
        sess.post.return_value = _resp(200, {"id": "job1234567890abcdef"})
        sess.get.side_effect = [
            requests.exceptions.ReadTimeout("status timed out"),
            self._done(),
            self._status("stable_diffusion"),
        ]
        _, used = self._run(sess)
        assert used == "StableHorde/stable_diffusion"
        assert sess.post.call_args.kwargs["json"]["models"] == ["stable_diffusion"]

    def test_401_rejected(self):
        import services.providers.stablehorde as mod

        sess = MagicMock(post=MagicMock(return_value=_resp(401)))
        with patch(f"{self.MOD}._get_session", return_value=sess):
            with pytest.raises(ValueError, match="Key 无效"):
                mod.try_stablehorde("cat", 512, 512, 1, {"stablehorde_key": "bad"}, lambda s: None)

    def test_403_rejected(self):
        import services.providers.stablehorde as mod

        sess = MagicMock(post=MagicMock(return_value=_resp(403)))
        with patch(f"{self.MOD}._get_session", return_value=sess):
            with pytest.raises(ValueError, match="403"):
                mod.try_stablehorde("cat", 512, 512, 1, {}, lambda s: None)

    def test_faulted_task(self):
        import services.providers.stablehorde as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"id": "job1234567890abcdef"})
        sess.get.return_value = _resp(200, {"faulted": True})
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ValueError, match="faulted"):
                mod.try_stablehorde("cat", 512, 512, 1, {}, lambda s: None)

    def test_submit_exhausted(self):
        import services.providers.stablehorde as mod

        sess = MagicMock(post=MagicMock(return_value=_resp(429, headers={})))
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ValueError, match="提交失败"):
                mod.try_stablehorde("cat", 512, 512, 1, {}, lambda s: None)

    def test_no_generations(self):
        import services.providers.stablehorde as mod

        sess = MagicMock()
        sess.post.return_value = _resp(200, {"id": "job1234567890abcdef"})
        sess.get.side_effect = [
            _resp(200, []),
            _resp(200, {"done": True}),
            _resp(200, {"generations": []}),
        ]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            with pytest.raises(ValueError, match="generations"):
                mod.try_stablehorde("cat", 512, 512, 1, {}, lambda s: None)


# ── HuggingFace（多模型回退 + 多响应格式）──────────────────────


class TestHuggingFace:
    MOD = "services.providers.huggingface"
    CFG = {"hf_token": "hf-test"}

    def test_success_direct_image(self):
        import services.providers.huggingface as mod

        resp = _resp(200, content=PNG_BYTES, content_type="image/png")
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, used = mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "HuggingFace" in used

    def test_success_list_b64(self):
        import services.providers.huggingface as mod

        resp = _resp(200, json_data=[{"generated_image": PNG_B64}])
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, _ = mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_success_data_b64(self):
        import services.providers.huggingface as mod

        resp = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, _ = mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_success_images_url(self):
        import services.providers.huggingface as mod

        resp = _resp(200, json_data={"images": [{"url": "https://cdn.example.com/h.png"}]})
        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, _ = mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401(self):
        import services.providers.huggingface as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(401)))):
            with pytest.raises(ValueError, match="Token 无效"):
                mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_429_then_success(self):
        import services.providers.huggingface as mod

        ok = _resp(200, content=PNG_BYTES, content_type="image/png")
        sess = MagicMock()
        sess.post.side_effect = [_resp(429, headers={}), ok]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_all_models_fail(self):
        import services.providers.huggingface as mod

        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(500)))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ValueError, match="所有 HuggingFace 模型均失败"):
                mod.try_hf_inference("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.huggingface as mod

        with pytest.raises(ValueError, match="Token"):
            mod.try_hf_inference("cat", 512, 512, 1, {}, lambda s: None)


# ── ModelsLab（提交/轮询 + 多模型回退）─────────────────────────


class TestModelsLab:
    MOD = "services.providers.modelslab"
    CFG = {"modelslab_key": "ml-test"}

    def test_success_direct(self):
        import services.providers.modelslab as mod

        resp = _resp(200, json_data={"status": "success", "output": ["https://cdn.example.com/m.png"]})
        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, used = mod.try_modelslab("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "ModelsLab" in used

    def test_success_via_poll(self):
        import services.providers.modelslab as mod

        sess = MagicMock()
        sess.post.side_effect = [
            _resp(200, json_data={"status": "processing", "id": "req1"}),
            _resp(200, json_data={"status": "success", "output": ["https://cdn.example.com/m.png"]}),
        ]
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch.object(mod.time, "sleep"),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, _ = mod.try_modelslab("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401(self):
        import services.providers.modelslab as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(401)))):
            with pytest.raises(ValueError, match="Key 无效"):
                mod.try_modelslab("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_402_quota(self):
        import services.providers.modelslab as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(402)))):
            with pytest.raises(ValueError, match="额度"):
                mod.try_modelslab("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_all_models_fail(self):
        import services.providers.modelslab as mod

        resp = _resp(200, json_data={"status": "error", "message": "x"})
        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ValueError, match="所有模型均失败"):
                mod.try_modelslab("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_missing_key(self):
        import services.providers.modelslab as mod

        with pytest.raises(ValueError, match="Key"):
            mod.try_modelslab("cat", 512, 512, 1, {}, lambda s: None)


# ── Segmind ────────────────────────────────────────────────────


class TestSegmind:
    MOD = "services.providers.segmind"
    CFG = {"segmind_key": "sg-test"}

    def test_success_b64(self):
        import services.providers.segmind as mod

        resp = _resp(200, json_data={"image": PNG_B64})
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, used = mod.try_segmind("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "Segmind" in used

    def test_success_direct_image(self):
        import services.providers.segmind as mod

        resp = _resp(200, content=PNG_BYTES, content_type="image/png")
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, _ = mod.try_segmind("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401(self):
        import services.providers.segmind as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(401)))):
            with pytest.raises(ValueError, match="Key 无效"):
                mod.try_segmind("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_402_quota(self):
        import services.providers.segmind as mod

        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(402)))):
            with pytest.raises(ValueError, match="额度不足"):
                mod.try_segmind("cat", 512, 512, 1, self.CFG, lambda s: None)

    def test_429_then_success(self):
        import services.providers.segmind as mod

        ok = _resp(200, json_data={"image": PNG_B64})
        sess = MagicMock()
        sess.post.side_effect = [_resp(429, headers={}), ok]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_segmind("cat", 512, 512, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_missing_key(self):
        import services.providers.segmind as mod

        with pytest.raises(ValueError, match="Segmind"):
            mod.try_segmind("cat", 512, 512, 1, {}, lambda s: None)


# ── xAI Grok ───────────────────────────────────────────────────


class TestXaiGrok:
    MOD = "services.providers.xai_grok"
    CFG = {"xai_key": "xk-test"}

    def test_success_b64(self):
        import services.providers.xai_grok as mod

        resp = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, used = mod.try_xai_grok("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "xAI" in used

    def test_success_url(self):
        import services.providers.xai_grok as mod

        resp = _resp(200, json_data={"data": [{"url": "https://cdn.example.com/x.jpg"}]})
        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, _ = mod.try_xai_grok("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_401_auth_error_not_retried(self):
        """401 → ProviderAuthError 立即抛出（不再重试后 RuntimeError）。"""
        import services.providers.xai_grok as mod
        from services.generation.errors import ProviderAuthError

        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(401)))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderAuthError):
                mod.try_xai_grok("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_429_then_success(self):
        import services.providers.xai_grok as mod

        ok = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        sess = MagicMock()
        sess.post.side_effect = [_resp(429), ok]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_xai_grok("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_missing_key(self):
        import services.providers.xai_grok as mod

        with pytest.raises(ValueError, match="Key"):
            mod.try_xai_grok("cat", 1024, 1024, 1, {}, lambda s: None)

    # ── 请求体钉子（2026-11 官方生图指南参数）──────────────────

    def test_payload_model_aspect_resolution(self):
        """默认模型/宽高比取最接近枚举/分辨率按长边分档。"""
        import services.providers.xai_grok as mod
        from config.model_catalog import XAI_IMAGE_DEFAULT

        ok = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        sess = MagicMock(post=MagicMock(return_value=ok))
        with patch(f"{self.MOD}._get_session", return_value=sess):
            mod.try_xai_grok("cat", 1344, 768, 7, self.CFG, lambda s: None)
        body = sess.post.call_args.kwargs["json"]
        assert body["model"] == XAI_IMAGE_DEFAULT
        assert body["aspect_ratio"] == "16:9"  # 1.75 最贴近 16/9
        assert body["resolution"] == "2k"  # 长边 1344 > 1024
        assert body["n"] == 1 and body["prompt"] == "cat"

        sess2 = MagicMock(post=MagicMock(return_value=ok))
        with patch(f"{self.MOD}._get_session", return_value=sess2):
            mod.try_xai_grok("cat", 1024, 1024, 7, self.CFG, lambda s: None)
        body2 = sess2.post.call_args.kwargs["json"]
        assert body2["aspect_ratio"] == "1:1" and body2["resolution"] == "1k"

    def test_configured_model_honored_when_unknown(self):
        """无 UI 族策略：目录外手改值按原样请求（自救助手），不静默改写。"""
        import services.providers.xai_grok as mod

        ok = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        sess = MagicMock(post=MagicMock(return_value=ok))
        cfg = {**self.CFG, "xai_model": "grok-imagine-image"}
        with patch(f"{self.MOD}._get_session", return_value=sess):
            _, used = mod.try_xai_grok("cat", 1024, 1024, 1, cfg, lambda s: None)
        assert sess.post.call_args.kwargs["json"]["model"] == "grok-imagine-image"
        assert "grok-imagine-image" in used

        cfg_new = {**self.CFG, "xai_model": "grok-imagine-image-3.0"}
        sess2 = MagicMock(post=MagicMock(return_value=ok))
        with patch(f"{self.MOD}._get_session", return_value=sess2):
            mod.try_xai_grok("cat", 1024, 1024, 1, cfg_new, lambda s: None)
        # 未在册的新快照 ID 原样送出（warn-but-honor）
        assert sess2.post.call_args.kwargs["json"]["model"] == "grok-imagine-image-3.0"


# ── Together AI ────────────────────────────────────────────────


class TestTogetherAi:
    MOD = "services.providers.together_ai"
    CFG = {"together_key": "tk-test"}

    def test_success_b64(self):
        import services.providers.together_ai as mod

        resp = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        with patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))):
            data, used = mod.try_together_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES and "TogetherAI" in used

    def test_success_url(self):
        import services.providers.together_ai as mod

        resp = _resp(200, json_data={"data": [{"url": "https://cdn.example.com/t.png"}]})
        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=resp))),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            data, _ = mod.try_together_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_402_quota_retries_then_runtime(self):
        import services.providers.together_ai as mod

        with (
            patch(f"{self.MOD}._get_session", return_value=MagicMock(post=MagicMock(return_value=_resp(402)))),
            patch.object(mod.time, "sleep"),
        ):
            with pytest.raises(ProviderQuotaError):
                mod.try_together_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)

    def test_404_model_offline_falls_back(self):
        """免费模型下线是供应商侧问题，不能以 fallback=False 终止整条链。"""
        import services.providers.together_ai as mod
        from services.generation.errors import ProviderInvalidResponseError

        with patch(
            f"{self.MOD}._get_session",
            return_value=MagicMock(post=MagicMock(return_value=_resp(404))),
        ):
            with pytest.raises(ProviderInvalidResponseError) as excinfo:
                mod.try_together_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert excinfo.value.fallback is True
        assert excinfo.value.retryable is False

    def test_429_then_success(self):
        import services.providers.together_ai as mod

        ok = _resp(200, json_data={"data": [{"b64_json": PNG_B64}]})
        sess = MagicMock()
        sess.post.side_effect = [_resp(429), ok]
        with patch(f"{self.MOD}._get_session", return_value=sess), patch.object(mod.time, "sleep"):
            data, _ = mod.try_together_ai("cat", 1024, 1024, 1, self.CFG, lambda s: None)
        assert data == PNG_BYTES

    def test_missing_key(self):
        import services.providers.together_ai as mod

        with pytest.raises(ValueError, match="Together"):
            mod.try_together_ai("cat", 1024, 1024, 1, {}, lambda s: None)


# ── Replicate FLUX（按官方 schema 分家构造请求）────────────────


class TestReplicateFlux:
    MOD = "services.providers.replicate_flux"
    CFG = {"replicate_key": "rk-test"}

    def _mock(self):
        ok = _resp(200, json_data={"id": "pred123", "status": "succeeded", "output": ["https://cdn.example.com/f.png"]})
        return MagicMock(post=MagicMock(return_value=ok))

    def _input_for(self, cfg, w=1024, h=1024, seed=5):
        import services.providers.replicate_flux as mod

        sess = self._mock()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            mod.try_replicate("cat", w, h, seed, cfg, lambda s: None)
        return sess, sess.post.call_args.kwargs["json"]["input"]

    def test_default_is_flux31_with_exact_size_and_no_seed(self):
        """官方 schema：flux-3.1-image 用精确宽高，没有 seed。"""
        sess, inp = self._input_for(self.CFG, 1920, 1080)
        assert sess.post.call_args.args[0].endswith("/models/black-forest-labs/flux-3.1-image/predictions")
        assert 256 <= inp["width"] <= 2048 and 256 <= inp["height"] <= 2048
        assert inp["width"] % 16 == 0 and inp["height"] % 16 == 0
        assert 1.6 < inp["width"] / inp["height"] < 1.9  # 横图仍是横图
        assert "seed" not in inp and "aspect_ratio" not in inp and inp["output_format"] == "png"

    def test_flux3_image_uses_aspect_and_resolution_tier(self):
        """官方 schema：flux-3-image 没有宽高与 seed，只有比例预设与分辨率档位。"""
        _sess, inp = self._input_for({**self.CFG, "replicate_model": "flux-3-image"}, 1920, 1080)
        assert inp["aspect_ratio"] == "16:9" and inp["resolution"] == "1.5k"
        _sess, inp = self._input_for({**self.CFG, "replicate_model": "flux-3-image"}, 720, 1280)
        assert inp["aspect_ratio"] == "9:16" and inp["resolution"] == "1k"
        assert "width" not in inp and "seed" not in inp

    def test_flux_pro_is_retired(self):
        """FLUX.1 [pro] 1.0 的端点已被 BFL 弃用：不在注册表，存量值归一化到默认。"""
        import services.providers.replicate_flux as mod

        assert "flux-pro" not in mod._MODELS
        sess, _ = self._input_for({**self.CFG, "replicate_model": "flux-pro"})
        assert sess.post.call_args.args[0].endswith("/models/black-forest-labs/flux-3.1-image/predictions")

    def test_flux2_pro_payload_shape(self):
        import services.providers.replicate_flux as mod

        sess = self._mock()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            _, used = mod.try_replicate(
                "cat", 1024, 1024, 5, {**self.CFG, "replicate_model": "flux-2-pro"}, lambda s: None
            )
        inp = sess.post.call_args.kwargs["json"]["input"]
        assert inp["prompt"] == "cat"
        assert inp["aspect_ratio"] == "custom"
        assert inp["width"] % 16 == 0 and inp["height"] % 16 == 0
        assert 256 <= inp["width"] <= 2048 and 256 <= inp["height"] <= 2048
        assert inp["output_format"] == "png"
        assert "num_outputs" not in inp  # 官方 schema 无此字段
        assert "black-forest-labs/flux-2-pro" in sess.post.call_args.args[0]
        assert "flux-2-pro" in used

    def test_flux_11_pro_clamps_32(self):
        import services.providers.replicate_flux as mod

        sess = self._mock()
        cfg = {**self.CFG, "replicate_model": "flux-1.1-pro"}
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            mod.try_replicate("cat", 1000, 1000, 5, cfg, lambda s: None)
        inp = sess.post.call_args.kwargs["json"]["input"]
        assert inp["width"] % 32 == 0 and inp["height"] % 32 == 0
        assert 256 <= inp["width"] <= 1440

    def test_flux_dev_follows_its_schema(self):
        """官方 schema：flux-dev 没有宽高字段，引导强度字段名是 guidance。"""
        sess, inp = self._input_for({**self.CFG, "replicate_model": "flux-dev"}, 1024, 576)
        assert sess.post.call_args.args[0].endswith("/models/black-forest-labs/flux-dev/predictions")
        assert inp["num_inference_steps"] == 28 and inp["guidance"] == 3.5
        assert inp["aspect_ratio"] == "16:9" and inp["megapixels"] == "1" and inp["seed"] == 5
        assert "width" not in inp and "guidance_scale" not in inp

    def test_stale_slug_normalized(self):
        """旧下拉里的无效项（flux-schnell 等）归一化到默认并记日志。"""
        import services.providers.replicate_flux as mod

        sess = self._mock()
        cfg = {**self.CFG, "replicate_model": "flux-schnell"}
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            mod.try_replicate("cat", 1024, 1024, 5, cfg, lambda s: None)
        assert "black-forest-labs/flux-3.1-image" in sess.post.call_args.args[0]


# ── BFL FLUX（FLUX.2 单端点生成+编辑）──────────────────────────


class TestBflFlux:
    MOD = "services.providers.bfl_flux"
    CFG = {"bfl_key": "bk-test"}

    def _ok(self):
        return _resp(200, json_data={"id": "t1", "polling_url": "https://api.bfl.ai/v1/get_result?id=t1"})

    def _poll_ready(self):
        return _resp(200, json_data={"status": "Ready", "result": {"sample": "https://cdn.example.com/b.png"}})

    def _run(self, cfg):
        import services.providers.bfl_flux as mod

        sess = MagicMock()
        sess.post.return_value = self._ok()
        sess.get.return_value = self._poll_ready()
        with (
            patch(f"{self.MOD}._get_session", return_value=sess),
            patch(f"{self.MOD}._safe_get_image", return_value=PNG_BYTES),
        ):
            out = mod.try_bfl_flux("cat", 1024, 1024, 9, cfg, lambda s: None)
        return sess, out

    def test_default_model_and_payload(self):
        """默认走 FLUX 3.1 Image：官方 schema 为 additionalProperties=false 且无 seed。"""
        sess, (data, used) = self._run(self.CFG)
        assert data == PNG_BYTES and "flux-3.1-image" in used
        assert sess.post.call_args.args[0].endswith("/v1/flux-3.1-image")
        body = sess.post.call_args.kwargs["json"]
        assert body["prompt"] == "cat" and body["width"] % 32 == 0
        assert body["output_format"] == "png"
        assert "seed" not in body and "images" not in body and "input_image" not in body

    def test_flux3_variants_follow_their_own_schemas(self):
        """FLUX 3 不接受 output_format 且关掉联网检索；Klein 才接受 seed。"""
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-3-image"})
        body = sess.post.call_args.kwargs["json"]
        assert sess.post.call_args.args[0].endswith("/v1/flux-3-image")
        assert "output_format" not in body and "seed" not in body and body["grounding"] is False
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-3-image-klein"})
        body = sess.post.call_args.kwargs["json"]
        assert body["seed"] == 9 and body["output_format"] == "png"

    def test_flux2_pro_payload_keeps_seed(self):
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-2-pro"})
        assert sess.post.call_args.args[0].endswith("/v1/flux-2-pro")
        body = sess.post.call_args.kwargs["json"]
        assert body["seed"] == 9 and body["output_format"] == "png"

    def test_i2i_on_flux31_follows_the_first_image(self):
        """官方编辑指南：参考图放 images，aspect_ratio / resolution 指向首图。"""
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-3.1-image", "_ref_image": PNG_BYTES})
        assert sess.post.call_args.args[0].endswith("/v1/flux-3.1-image")
        body = sess.post.call_args.kwargs["json"]
        assert len(body["images"]) == 1 and "input_image" not in body
        assert body["aspect_ratio"] == "match_first_image" and body["resolution"] == "match_first_image"
        assert "width" not in body and "seed" not in body

    def test_i2i_on_flux3_uses_match_input(self):
        """FLUX 3 的 aspect_ratio 没有 match_first_image：留空取 auto，分辨率取 match_input。"""
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-3-image", "_ref_image": PNG_BYTES})
        assert sess.post.call_args.args[0].endswith("/v1/flux-3-image")
        body = sess.post.call_args.kwargs["json"]
        assert body["resolution"] == "match_input"
        assert "aspect_ratio" not in body and "width" not in body

    def test_i2i_forces_flux2_pro_for_unverified_models(self):
        """编辑输入仅对 2-pro 验证：1.1-pro / 2-max 配置下图生图一律走 2-pro。"""
        for model in ("flux-pro-1.1", "flux-2-max"):
            sess, _ = self._run({**self.CFG, "bfl_model": model, "_ref_image": PNG_BYTES})
            assert sess.post.call_args.args[0].endswith("/v1/flux-2-pro"), model
            assert "input_image" in sess.post.call_args.kwargs["json"]

    def test_i2i_keeps_configured_2pro(self):
        sess, _ = self._run({**self.CFG, "bfl_model": "flux-2-pro", "_ref_image": PNG_BYTES})
        assert sess.post.call_args.args[0].endswith("/v1/flux-2-pro")
        body = sess.post.call_args.kwargs["json"]
        assert body["input_image"]  # base64 参考图
