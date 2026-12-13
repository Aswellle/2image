"""
services/providers/modelslab.py — ModelsLab API 接口  v2
──────────────────────────────────────────────────────────
批量变体失败根因：
  1. 并发：多线程同时提交 → 触发并发限制 → 返回 error 状态
  2. 轮询超时太短：_MAX_POLL=12×5s=60s，ModelsLab 实际
     处理时间可达 2~5 分钟（FLUX 尤甚）
  3. seed 参数传整数，ModelsLab 要求字符串类型
  4. guidance_scale 传 Python float，其余参数用 str → 混合类型
     在某些模型上触发 422 参数验证错误
  5. flux 模型的 guidance_scale 在 ModelsLab 上要传 1.0（不支持 <1）

v2 修复：
  1. 进程级串行锁（_ML_LOCK）：同一时刻只有 1 个 ModelsLab 请求在飞
  2. 轮询延长至 36×10s = 360s（6分钟），适应排队时间
  3. 所有数值参数统一为 str 类型（ModelsLab API 规范）
  4. flux 模型 guidance_scale 设为 "7.5"（兼容最广泛）
  5. 请求完成后才更新时间戳
  6. 网络下载超时提升至 120s
"""

import threading
import time
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    DeadlineExceeded,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderQuotaError,
    ProviderTransientError,
)
from services.providers._net import (
    fit_size,
    get_session as _get_session,
    mark_billed,
    reset_billed,
    retry_after_seconds as _retry_after,
    safe_get_image as _safe_get_image,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "modelslab",
    "name": "ModelsLab (付费订阅)",
    "category": "free",
    "config_key": "modelslab_key",
}


# ── 进程级串行锁 ─────────────────────────────────────────────────
_ML_LOCK = threading.Lock()
_LAST_DONE_TS = [0.0]
_MIN_INTERVAL = 2.0  # ModelsLab 限速相对宽松，2s 间隔足够

_API_URL = "https://modelslab.com/api/v6/images/text2img"
_FETCH_URL = "https://modelslab.com/api/v6/images/fetch"
_TIMEOUT = 90
_MAX_POLL = 36  # 36 × 10s = 360s（6分钟），适应免费 tier 长队列
_POLL_INTERVAL = 10

# 模型列表：(model_id, steps, guidance_scale_str, has_neg)
# 注意：所有数值参数统一为 str，guidance_scale 也是
_ML_MODELS = [
    ("flux", "20", "7.5", False),
    ("sdxl", "30", "7.5", True),
    ("realistic-vision-v51", "30", "7.0", True),
    ("sd-1.5", "25", "7.0", True),
]
_ML_HQ_MODELS = [
    ("flux", "25", "7.5", False),
    ("sdxl", "35", "8.0", True),
    ("realistic-vision-v51", "35", "7.5", True),
]

_HQ_NEGATIVE = (
    "ugly, deformed, noisy, blurry, distorted, out of focus, "
    "bad anatomy, extra limbs, poorly drawn face, poorly drawn hands, "
    "missing fingers, extra fingers, watermark, text, logo"
)


def _download_image(url: str, log: Callable) -> bytes:
    """下载图片，带重试。safe_get_image 验证 URL 及所有重定向目标。"""
    for attempt in range(1, 4):
        try:
            data = _safe_get_image(url, timeout=120)
            if len(data) >= 1024:
                return data
            log(f"    下载数据过小（{len(data)}B），重试{attempt}…")
        except DeadlineExceeded:
            raise  # 任务到点：不是下载故障，不重试
        except Exception as e:
            log(f"    下载失败({attempt}): {e}")
            if attempt < 3:
                time.sleep(5)
    raise ProviderTransientError(f"图片下载失败：{url[:80]}")


def try_modelslab(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    key = cfg.get("modelslab_key", "").strip()
    if not key:
        raise ProviderConfigError(
            "需要 ModelsLab API Key！\n注册并充值后获取（付费订阅，无免费层）：https://modelslab.com"
        )

    hq_mode = bool(cfg.get("variant_hq", False))
    mode_tag = "HQ变体" if hq_mode else "标准"
    model_list = _ML_HQ_MODELS if hq_mode else _ML_MODELS
    log(f"► ModelsLab（免费 100次/天）[{mode_tag}]…")

    # 等比缩放：分别钳制两边会把 1920×1080 压成 1024×1024 方图
    sw, sh = fit_size(w, h, 1024, 64, 256)

    for model_id, steps_str, guidance_str, has_neg in model_list:
        log(f"  模型: {model_id}  {sw}×{sh}  steps={steps_str}")

        # ── 所有数值参数统一为字符串（ModelsLab API 要求）────────
        payload: dict = {
            "key": key,
            "model_id": model_id,
            "prompt": prompt,
            "width": str(sw),
            "height": str(sh),
            "samples": "1",
            "num_inference_steps": steps_str,
            "guidance_scale": guidance_str,
            "seed": str(seed % 2_147_483_647),
            "safety_checker": "no",
            "enhance_prompt": "yes" if hq_mode else "no",
            "base64": "no",
        }
        if has_neg:
            payload["negative_prompt"] = _HQ_NEGATIVE

        # ── 仅用锁保护限速 + 发包，响应处理和等待均在锁外 ────────
        _resp = None
        _net_error = None
        with _ML_LOCK:
            gap = time.time() - _LAST_DONE_TS[0]
            if gap < _MIN_INTERVAL:
                time.sleep(_MIN_INTERVAL - gap)
            # 提交即可能消耗额度：提交后的失败不得换模型重提
            mark_billed()
            try:
                _resp = _get_session().post(_API_URL, json=payload, timeout=_TIMEOUT)
            except requests.exceptions.ConnectionError as e:
                _net_error = ("conn", e)
            except requests.exceptions.Timeout:
                _net_error = ("timeout", None)
            _LAST_DONE_TS[0] = time.time()

        # ── 锁外处理响应 ─────────────────────────────────────────
        if _net_error:
            # 提交超时/断连时服务端可能已接收任务：换模型重提会重复计费
            kind, _exc = _net_error
            label = "网络错误" if kind == "conn" else "提交超时"
            log(f"    {label}，不再换模型重提")
            raise ProviderTransientError("ModelsLab 提交失败，请求可能已被服务端接收")

        sc = _resp.status_code
        log(f"    提交状态:{sc}")

        if sc == 401:
            raise ProviderAuthError("ModelsLab API Key 无效，请检查设置")
        if sc == 402:
            raise ProviderQuotaError("ModelsLab 额度不足：账户余额不够或订阅已到期，请前往 https://modelslab.com 充值")
        if sc == 429:
            ra = _resp.headers.get("Retry-After", "")
            w2 = _retry_after(ra, default=10)
            log(f"    429 限速，等待 {w2}s…")
            reset_billed()  # 请求被拒收，没有计费
            _wait(w2, cfg)  # 锁外等待，不阻塞其他线程
            continue
        if sc not in (200, 201):
            if sc == 408 or sc >= 500:
                # 服务端出错时请求可能已被接收：换模型重提会重复计费
                raise ProviderTransientError(f"ModelsLab 提交失败（HTTP {sc}），请求可能已被服务端接收")
            log(f"    {sc}，换模型…")
            continue

        try:
            j = _resp.json()
        except Exception as exc:
            # 2xx 之后解析不出响应体：任务可能已受理，不能换模型重提
            raise ProviderInvalidResponseError("ModelsLab 响应无法解析，请求可能已被服务端接收") from exc

        status = j.get("status", "")

        # ── 状态：success → 直接下载（锁外）────────────────────────
        if status == "success":
            outputs = j.get("output", [])
            if not outputs:
                # 服务端回了成功：这一笔可能已经计费，换模型重提就是再付一次
                raise ProviderInvalidResponseError("ModelsLab 返回成功但没有图片")
            try:
                img_bytes = _download_image(outputs[0], log)
            except ProviderError as e:
                # 图片已生成（可能已计费）：下载失败不得换模型重新提交
                raise ProviderInvalidResponseError(f"ModelsLab 图片下载失败：{e}") from e
            log(f"  ✓ ModelsLab/{model_id} 成功，{len(img_bytes) // 1024}KB")
            return (img_bytes, f"ModelsLab/{model_id}")

        # ── 状态：processing → 轮询（锁外）─────────────────────────
        if status in ("processing", "queued"):
            fetch_id = j.get("id")
            if not fetch_id:
                # 有些版本在 future_links 里
                fl = j.get("future_links", [])
                fetch_id = fl[0] if fl else None
            if not fetch_id:
                # 任务已被受理却拿不到任务 ID：结果取不回来，也不能再提交一笔
                raise ProviderInvalidResponseError("ModelsLab 已受理任务但没有返回任务 ID，无法取回结果")

            log(f"    队列处理中（id={fetch_id}），开始轮询（最多{_MAX_POLL * _POLL_INTERVAL}s）…")
        # ── 锁外轮询 ─────────────────────────────────────────────
        if status in ("processing", "queued") and fetch_id:
            poll_result = None
            for i in range(_MAX_POLL):
                _wait(_POLL_INTERVAL, cfg)
                try:
                    fr = _get_session().post(_FETCH_URL, json={"key": key, "request_id": str(fetch_id)}, timeout=30)
                    fj = fr.json()
                except Exception as e:
                    log(f"    [{i + 1}/{_MAX_POLL}] 轮询异常: {e}")
                    continue

                fs = fj.get("status", "")
                log(f"    [{i + 1}/{_MAX_POLL}] status={fs}")

                if fs == "success":
                    fout = fj.get("output", [])
                    if fout:
                        try:
                            img_bytes = _download_image(fout[0], log)
                        except ProviderError as e:
                            # 任务已成功（可能已计费）：换模型重提会重复计费
                            raise ProviderInvalidResponseError(f"ModelsLab 轮询结果下载失败：{e}") from e
                        log(f"  ✓ ModelsLab/{model_id} 轮询成功，{len(img_bytes) // 1024}KB")
                        poll_result = (img_bytes, f"ModelsLab/{model_id}")
                    break
                if fs in ("failed", "error"):
                    log(f"    生成失败: {fj.get('message', fj.get('error', ''))}")
                    break
            else:
                # 任务仍在服务端排队或生成：换模型重提会重复计费
                log(f"    {_MAX_POLL * _POLL_INTERVAL}s 内未完成")
                raise ProviderTransientError(
                    f"ModelsLab 任务在 {_MAX_POLL * _POLL_INTERVAL}s 内未完成，可能仍在服务端生成"
                )

            if poll_result:
                return poll_result
            continue

        # ── 其他错误状态 ──────────────────────────────────────────
        err = j.get("message", j.get("error", str(j)[:120]))
        log(f"    错误状态 '{status}': {err}，换模型…")

    raise ProviderTransientError("ModelsLab 所有模型均失败\n请检查 API Key 或访问 https://modelslab.com 查看服务状态。")
