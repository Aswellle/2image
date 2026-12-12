"""
services/providers/pollinations.py — Pollinations.AI 接口  v5
──────────────────────────────────────────────────────────────
批量变体失败根因（v3 残留 bug）：
  · _LAST_REQ_TIME 在请求发出前就更新，导致计时从"请求开始"算起
  · 若请求本身耗时 < 15s，下一线程拿到锁后 wait_for_slot 认为间隔已够，
    实际上上一请求刚结束没多久，仍触发限速

v4 修复：
  · _LAST_REQ_TIME 只在请求完全结束（成功/失败/超时）后才更新
  · 官方匿名限速：每 15s 一次；锁内等待保证严格串行
  · 500/503 指数退避重试（最多 3 次）
  · 超时提升至 180s，兼顾高负载场景

v5 修复（2026-07）：
  · Pollinations 已上线新平台 gen.pollinations.ai（"Pollen credits"），
    新文档要求大多数接口带 Bearer/?key= 鉴权；旧版 image.pollinations.ai
    /prompt/{prompt} 端点是否仍完全支持匿名调用未被官方文档确认。
  · 保留旧端点作为主路径（大概率仍可用，无需 Key），但新增可选的
    pollinations_key 配置——填了就以 ?key= 形式带上，两不误；
    同时对 401 给出明确指向 enter.pollinations.ai 的错误提示，
    不再和其它失败原因混在一起变成一句模糊的"所有模型均失败"。
"""

import threading
import time
import urllib.parse
import requests
from typing import Callable, Tuple
from services.generation.errors import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderInvalidResponseError,
    ProviderTransientError,
)
from services.providers._net import (
    UnsafeURLError as _UnsafeURLError,
    get_session as _get_session,
    secure_get as _secure_get,
    retry_after_seconds as _retry_after,
    validate_image_url as _validate_image_url,
    wait_before_retry as _wait,
    read_bounded as _read_bounded,
)

PROVIDER_INFO = {
    "id": "pollinations",
    "name": "Pollinations.AI (免费·无需Key)",
    "category": "free",
    "config_key": None,
}

# ── 进程级串行锁：保证同一时刻只有 1 个 Pollinations 请求在飞 ────────
_POLL_LOCK = threading.Lock()
_LAST_DONE_TS = [0.0]  # 上次请求【完成】时间戳（关键：完成后才写入）

_MIN_INTERVAL = 16.0  # 官方匿名限速 15s，留 1s 余量
# 2026-11 实测校准（GET /image.pollinations.ai/models 与逐模型生成探测）：
# 匿名层官方在册仅 "sana"，flux/turbo/gptimage 匿名可生成，
# flux-realism 为已退役旧名（请求被静默回退，不再单列），
# nanobanana/seedream/kontext 匿名层 403（需付费层）。
_POLL_MODELS_STD = ["flux", "turbo", "sana"]
_POLL_MODELS_HQ = ["flux", "gptimage", "sana"]
_BASE_URL = "https://image.pollinations.ai/prompt/{prompt}"
_TIMEOUT = 180
_MAX_RETRY = 3
_MAX_REDIRECTS = 5


def _get_checked(url: str, params: dict | None):
    """GET with per-hop redirect validation and DNS pinning.

    ``allow_redirects=True`` 会先把请求打到重定向目标、之后才校验最终
    URL，中间跳可以短暂访问内网地址。这里关闭自动重定向，每一跳都先
    解析并把连接固定到校验过的公网 IP（防 DNS rebinding）。
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        try:
            resp = _secure_get(
                _get_session(),
                current,
                params=params,
                timeout=_TIMEOUT,
                allow_redirects=False,
            )
        except _UnsafeURLError as exc:
            raise ProviderInvalidResponseError(f"Pollinations 地址未通过安全校验: {current[:100]}") from exc
        params = None  # query 只对首个 URL 生效，重定向目标自带参数
        if not (300 <= resp.status_code < 400):
            return resp
        location = resp.headers.get("Location")
        resp.close()
        if not location:
            raise ProviderInvalidResponseError("Pollinations 重定向缺少 Location 头")
        current = urllib.parse.urljoin(current, location)
    raise ProviderInvalidResponseError(f"Pollinations 重定向次数过多（>{_MAX_REDIRECTS}）")


def try_pollinations(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    """线程安全地调用 Pollinations.AI，遵守官方 15s 限速。"""
    if not cfg.get("pollinations_enabled", True):
        raise ProviderConfigError("Pollinations.AI 已在「🆓 免费配置」中关闭")
    hq_mode = bool(cfg.get("variant_hq", False))
    mode_tag = "HQ变体" if hq_mode else "标准"
    log(f"► Pollinations.AI（完全免费，无需 Key）[{mode_tag}]…")

    def _snap(v: int, mx: int = 1280) -> int:
        return min(max(64, (v // 64) * 64), mx)

    sw = _snap(w)
    sh = _snap(h)
    enc = urllib.parse.quote(prompt, safe="")
    model_list = _POLL_MODELS_HQ if hq_mode else _POLL_MODELS_STD
    api_key = cfg.get("pollinations_key", "").strip()  # 可选，新平台可能需要

    for model in model_list:
        log(f"  模型: {model}  {sw}×{sh}" + (" [enhance=true]" if hq_mode else ""))
        url = _BASE_URL.format(prompt=enc)
        params = {
            "width": sw,
            "height": sh,
            "seed": seed % 2_147_483_647,
            "model": model,
            "nologo": "true",
            "enhance": "true" if hq_mode else "false",
        }
        if api_key:
            params["key"] = api_key

        result = None

        # ── 持锁范围仅限限速等待：锁释放后再发 HTTP 请求 ──────────
        # 修复：原版锁覆盖整个 HTTP 调用，导致批量 N 线程完全串行。
        # 正确做法：只在锁内等待最小间隔，锁外并发执行实际请求。
        with _POLL_LOCK:
            gap = time.time() - _LAST_DONE_TS[0]
            if gap < _MIN_INTERVAL:
                wait = _MIN_INTERVAL - gap
                log(f"  [Pollinations] 限速等待 {wait:.1f}s…")
                _wait(wait, cfg)
            # 预占时间槽后立即释放锁，让其他线程进入等待队列
            _LAST_DONE_TS[0] = time.time()

        # HTTP 请求在锁外执行，多线程可真正并发
        for attempt in range(1, _MAX_RETRY + 1):
            try:
                resp = _get_checked(url, params)
            except requests.exceptions.ConnectionError as e:
                log(f"    网络错误: {e}")
                break
            except requests.exceptions.Timeout:
                log(f"    超时（{_TIMEOUT}s）第{attempt}次")
                if attempt < _MAX_RETRY:
                    _wait(10 * attempt, cfg)
                    continue
                break

            sc = resp.status_code
            ct = resp.headers.get("Content-Type", "")
            log(f"    [{attempt}] 状态:{sc}  ct:{ct}")

            if sc == 401:
                raise ProviderAuthError(
                    "Pollinations.AI 返回 401（新平台可能已要求鉴权）\n"
                    "请前往 https://enter.pollinations.ai 获取 Key，"
                    "填入「免费接口配置」的 Pollinations Key 后重试"
                )

            if sc in (429, 503):
                ra = resp.headers.get("Retry-After", "")
                w2 = _retry_after(ra, default=max(_MIN_INTERVAL, 20))
                log(f"    限速/不可用，等待 {w2:.0f}s…")
                _wait(w2, cfg)
                if attempt < _MAX_RETRY:
                    continue
                break

            if sc == 500:
                w2 = 15 * attempt
                log(f"    服务器 500，等待 {w2}s…")
                _wait(w2, cfg)
                if attempt < _MAX_RETRY:
                    continue
                break

            if sc != 200:
                log(f"    {sc}，换模型…")
                break

            if "image" not in ct:
                log(f"    非图片响应({ct})，换模型…")
                break

            # 重定向后的最终地址也要过 SSRF 校验，内容读取限长
            if not _validate_image_url(resp.url):
                log("    重定向后地址未通过安全校验，放弃…")
                break

            img_data = _read_bounded(resp)
            if len(img_data) < 1024:
                log("    数据过小，换模型…")
                break

            log(f"  ✓ Pollinations/{model} 成功 {len(img_data) // 1024}KB")
            result = (img_data, f"Pollinations/{model}")
            break

        # 请求完成后更新实际完成时间戳（GIL 保证 list 赋值原子性）
        _LAST_DONE_TS[0] = time.time()

        if result:
            return result

    raise ProviderTransientError(
        "Pollinations.AI 所有模型均失败\n"
        "原因：匿名限速(15s/次)、服务不可用或网络异常\n"
        "建议换用硅基流动；注册免费账号可提速：https://auth.pollinations.ai"
    )
