"""
services/providers/stablehorde.py — StableHorde 兜底接口  v2
──────────────────────────────────────────────────────────────
批量变体失败根因：
  1. 并发提交多个任务 → 匿名 key 被限流（RC 429/503），
     现有代码直接 raise_for_status() 不处理
  2. 轮询容忍度太低：i==4 时 wait>90s 就放弃，批量时队列确实更长
  3. 图片 URL 是 R2 存储地址，有时直接 GET 会重定向或需要特定 header

v2 修复：
  1. 进程级串行锁：同一时刻只有 1 个 StableHorde 提交请求在飞
  2. 提交失败时重试（最多 3 次，指数退避）
  3. 轮询超时提升：最多等 120s 而不是 60s；wait>90s 判断延后到 i>=10
  4. 图片下载加重定向跟随 + 重试
  5. 动态调整轮询间隔（前期 3s，队列长时 5s）

v3（2026-12-26）：模型不再写死。提交前查 GET /status/models，从候选里挑
当前有 worker 的（Flux.1-Schnell fp8 (Compact) → AlbedoBase XL 3.1 →
stable_diffusion），各带官方推荐的采样参数——此前写死的 DreamShaper XL
在官方模型列表里已无 worker。
"""

import threading
import time
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderAuthError,
    ProviderInvalidResponseError,
    ProviderPolicyError,
    ProviderTransientError,
)
from services.providers._net import (
    fit_size,
    get_session as _get_session,
    retry_after_seconds as _retry_after,
    safe_get_image as _safe_get_image,
    safe_error_text as _safe_error_text,
    wait_before_retry as _wait,
)

PROVIDER_INFO = {
    "id": "stablehorde",
    "name": "StableHorde (兜底)",
    "category": "free",
    "config_key": "stablehorde_key",
    "key_optional": True,  # 匿名 Key "0000000000" 也可用
}


_BASE = "https://stablehorde.net/api/v2"
_AGENT = "TextToImageTool:11.0:local"

# ── 进程级串行锁（仅锁提交，轮询在锁外进行）────────────────────────
_SH_LOCK = threading.Lock()
_LAST_DONE_TS = [0.0]
_MIN_INTERVAL = 3.0  # StableHorde 提交间隔（官方无明确限制，3s 保守）

# 候选模型按「新 → 旧」排列，各带官方推荐的采样参数；提交前查一次
# GET /status/models，取第一个当前有 worker 在跑的。Horde 的模型随 worker
# 上下线：此前的首选 Dreamshaper 8 已从列表消失，DreamShaper XL 现在也没有
# worker，请求只会一直排队。状态查询失败时退回长期在线的 stable_diffusion。
_SD_PARAMS = {"steps": 20, "cfg_scale": 7.5, "karras": True, "sampler_name": "k_dpmpp_2m"}
# FLUX.1 [schnell] 是蒸馏模型：官方推荐 1~4 步、关闭 guidance
_FLUX_PARAMS = {"steps": 4, "cfg_scale": 1.0, "karras": False, "sampler_name": "k_euler"}
_CANDIDATES: tuple[tuple[str, dict], ...] = (
    ("Flux.1-Schnell fp8 (Compact)", _FLUX_PARAMS),
    ("AlbedoBase XL 3.1", _SD_PARAMS),
    ("stable_diffusion", _SD_PARAMS),
)


def _pick_model(cfg: dict, log: Callable) -> Tuple[str, dict]:
    """挑一个当前有 worker 在跑的候选模型及其采样参数。"""
    online: dict[str, int] = {}
    try:
        resp = _get_session().get(f"{_BASE}/status/models", headers={"Client-Agent": _AGENT}, timeout=10)
        if resp.status_code == 200:
            online = {
                str(item.get("name")): int(item.get("count") or 0)
                for item in resp.json()
                if isinstance(item, dict) and item.get("name")
            }
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        log(f"  模型状态查询失败，按兜底模型提交: {exc}")
    for name, params in _CANDIDATES:
        if online.get(name, 0) > 0:
            log(f"  模型: {name}（{online[name]} 个 worker 在线）")
            return name, params
    return _CANDIDATES[-1]


def try_stablehorde(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    api_key = cfg.get("stablehorde_key", "").strip() or "0000000000"
    anon = api_key == "0000000000"
    log(f"► StableHorde（{'匿名' if anon else '自定义Key'}）…")

    model, gen_params = _pick_model(cfg, log)

    # 等比缩放：分别钳制两边会把 1920×1080 压成 1024×1024 方图
    sw, sh = fit_size(w, h, 1024, 64, 64)

    sub_headers = {
        "apikey": api_key,
        "Content-Type": "application/json",
        "Client-Agent": _AGENT,
    }
    sub_body = {
        "prompt": prompt,
        "params": {
            "width": sw,
            "height": sh,
            "seed": str(seed % 2_147_483_647),
            "n": 1,
            **gen_params,
        },
        "models": [model],
        "shared": True,
        "r2": True,
        "slow_workers": True,  # 允许慢速 worker，增加成功率
    }

    # ── 串行提交（持锁，防止匿名并发被拒）──────────────────────────
    job_id = None
    with _SH_LOCK:
        gap = time.time() - _LAST_DONE_TS[0]
        if gap < _MIN_INTERVAL:
            time.sleep(_MIN_INTERVAL - gap)

        for attempt in range(1, 4):
            try:
                resp = _get_session().post(f"{_BASE}/generate/async", headers=sub_headers, json=sub_body, timeout=30)
            except requests.exceptions.ConnectionError as e:
                log(f"    提交网络错误({attempt}): {e}")
                if attempt < 3:
                    _wait(5, cfg)
                    continue
                break
            except requests.exceptions.Timeout:
                log(f"    提交超时({attempt})")
                if attempt < 3:
                    _wait(5, cfg)
                    continue
                break

            sc = resp.status_code
            log(f"    提交[{attempt}] 状态:{sc}")

            if sc == 403:
                raise ProviderPolicyError("StableHorde 拒绝请求（403）\n可能原因：API Key 被封禁或内容违规")
            if sc == 401:
                raise ProviderAuthError("StableHorde API Key 无效")
            if sc in (429, 503):
                ra = resp.headers.get("Retry-After", "")
                w2 = _retry_after(ra, default=10 * attempt)
                log(f"    限速/服务繁忙，等待 {w2}s…")
                _wait(w2, cfg)
                if attempt < 3:
                    continue
                break
            if sc not in (200, 202):
                err = _safe_error_text(resp)
                log(f"    {sc}: {err}，重试{attempt}…")
                if attempt < 3:
                    _wait(5, cfg)
                    continue
                break

            job_id = resp.json().get("id")
            if job_id:
                break
            log("    响应无 id，重试…")
            if attempt < 3:
                _wait(3, cfg)

        _LAST_DONE_TS[0] = time.time()

    if not job_id:
        raise ProviderTransientError(
            "StableHorde 提交失败（多次重试后无 job_id）\n建议：服务繁忙，请稍后再试或换用其他接口"
        )

    log(f"  任务 {job_id[:8]}… 开始轮询…")

    # ── 轮询（锁外进行，不阻塞其他线程提交）────────────────────────
    chk_headers = {"Client-Agent": _AGENT}
    max_poll = 40  # 40 × 动态间隔，最多约 3 分钟
    slow_count = 0

    for i in range(max_poll):
        # 动态间隔：前 20 次 3s，之后 5s；等待期间可被取消立即中断
        poll_interval = 3 if i < 20 else 5
        _wait(poll_interval, cfg)

        try:
            chk = _get_session().get(f"{_BASE}/generate/check/{job_id}", headers=chk_headers, timeout=15)
            chk.raise_for_status()
            d = chk.json()
        except Exception as e:
            log(f"  [{i + 1}/{max_poll}] 轮询异常: {e}")
            continue

        if d.get("faulted"):
            raise ProviderTransientError("StableHorde 任务执行失败（faulted=true）")

        done = d.get("done", False)
        wait = d.get("wait_time", 0) or 0
        pos = d.get("queue_position", "?")
        proc = d.get("processing", 0)
        log(f"  [{i + 1}/{max_poll}] done={done} 队列={pos} 预计{wait}s processing={proc}")

        if done:
            break

        # 只在早期且等待时间极长（>180s）时才放弃
        if i >= 10 and int(wait) > 180:
            slow_count += 1
            if slow_count >= 3:  # 连续 3 次都显示 >180s 才放弃
                raise ProviderTransientError(
                    f"StableHorde 队列持续过长（预计 {wait}s），放弃\n建议：换用硅基流动或其他接口"
                )
    else:
        raise ProviderTransientError(f"StableHorde {max_poll * 4}s 内未完成，放弃")

    # ── 获取结果 ─────────────────────────────────────────────────
    try:
        result = _get_session().get(f"{_BASE}/generate/status/{job_id}", headers=chk_headers, timeout=30)
        result.raise_for_status()
    except Exception as e:
        raise ProviderTransientError(f"StableHorde 获取结果失败: {e}")

    gens = result.json().get("generations", [])
    if not gens:
        raise ProviderInvalidResponseError("StableHorde 返回无 generations")

    gen = gens[0]
    img_url = gen.get("img", "")
    model = gen.get("model", "unknown")

    if not img_url:
        raise ProviderInvalidResponseError("StableHorde generation 无 img URL")

    log(f"  下载图片: {img_url[:60]}…")
    # 下载带重试（R2 URL 偶尔需要重定向；safe_get_image 验证所有重定向目标）
    for attempt in range(1, 4):
        try:
            data = _safe_get_image(img_url, timeout=60)
            if len(data) >= 1024:
                log(f"  ✓ StableHorde/{model} 成功，{len(data) // 1024}KB")
                return data, f"StableHorde/{model}"
            log(f"    图片数据过小({len(data)}B)，重试{attempt}…")
        except Exception as e:
            log(f"    下载失败({attempt}): {e}")
            if attempt < 3:
                _wait(5, cfg)

    raise ProviderTransientError(f"StableHorde 图片下载失败（3次重试）: {img_url[:60]}")
