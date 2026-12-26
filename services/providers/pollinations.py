"""
services/providers/pollinations.py — Pollinations.AI 接口  v6
──────────────────────────────────────────────────────────────
2026-12-26 按官方文档重写为两条通道：

匿名（Classic，image.pollinations.ai）
  · 官方说明「One model」：模型端点只返回 sana。
  · 输出压进 768×768 的像素面积并保持比例；每个 IP 至少间隔 45 秒一张，
    超限返回 402 并带 Retry-After。
  · 只传文档参数表里的 width / height / seed。model / nologo / enhance 都
    不在表内，此前靠它们切 flux / turbo / gptimage 已无依据。

带 Key（gen.pollinations.ai）
  · GET /image/{prompt} + Authorization: Bearer，模型见官方 /image/models。
  · 只用 Quest 余额可付的型号（模型表 paid_only=false）：首个 Key 自动
    赠送 $0.25 Quest 余额；paid_only 的型号要付费余额，这里不碰。
  · Classic 不认 key（文档：「No keys in URLs」），旧的 ?key= 拼接作废。

串行限速沿用「请求完成后才计时」的做法：上一请求结束时才写时间戳，
持锁只做等待与预占时间槽，HTTP 请求在锁外发出。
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
    ProviderQuotaError,
    ProviderTransientError,
)
from services.providers._net import (
    UnsafeURLError as _UnsafeURLError,
    fit_size,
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

# ── 匿名 Classic ────────────────────────────────────────────────
_CLASSIC_URL = "https://image.pollinations.ai/prompt/{prompt}"
_CLASSIC_MODEL = "sana"
_CLASSIC_INTERVAL = 46.0  # 官方：每个 IP 至少间隔 45 秒，留 1 秒余量
_CLASSIC_AREA_SIDE = 768  # 官方：至多 768×768 像素面积，比例保持

# ── 带 Key 的 gen 接口 ───────────────────────────────────────────
_GEN_URL = "https://gen.pollinations.ai/image/{prompt}"
_GEN_INTERVAL = 3.0  # moss-image 每用户 20 次/分钟，按链上最紧的型号留余量
# 模型顺序即回退顺序；都只花 Quest 余额，单价依次 $0.004 / $0.002 / $0.002
_GEN_MODELS_STD = ["tongyi-mai/z-image-turbo", "black-forest-labs/flux.1-schnell", "openmoss/moss-image"]
# 高质量链：Klein 4B 可出 2.4MP，FLUX 1.1 Pro 是上一代的画质款，Turbo 兜底
_GEN_MODELS_HQ = ["black-forest-labs/flux.2-klein-4b", "black-forest-labs/flux.1.1-pro", "tongyi-mai/z-image-turbo"]

_TIMEOUT = 180
_MAX_RETRY = 3
_MAX_REDIRECTS = 5


def _fit_area(w: int, h: int, side: int) -> tuple[int, int]:
    """等比缩进 side×side 的像素面积上限，边长对齐到 16。

    Classic 会把超限请求缩进 768×768 的面积；先在本地算出实际出图尺寸，
    日志里的宽高才是真的，分别钳制两边还会丢掉用户选的比例。
    """
    w, h = max(16, int(w)), max(16, int(h))
    if w * h > side * side:
        scale = (side * side / (w * h)) ** 0.5
        w, h = int(w * scale + 0.5), int(h * scale + 0.5)
    short, long_ = min(w, h), max(w, h)
    short = max(16, round(short / 16.0) * 16)
    long_ = max(16, round(long_ / 16.0) * 16)
    # 取整可能略微超出面积上限：从长边退一档
    while short * long_ > side * side and long_ > 16:
        long_ -= 16
    return (long_, short) if w >= h else (short, long_)


def _get_checked(url: str, params: dict | None, headers: dict | None = None):
    """GET with per-hop redirect validation and DNS pinning.

    ``allow_redirects=True`` 会先把请求打到重定向目标、之后才校验最终
    URL，中间跳可以短暂访问内网地址。这里关闭自动重定向，每一跳都先
    解析并把连接固定到校验过的公网 IP（防 DNS rebinding）。

    ``headers`` 只发给第一跳：重定向目标多半是 CDN，Authorization 头
    不能跟着泄露过去。
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        try:
            resp = _secure_get(
                _get_session(),
                current,
                params=params,
                headers=headers,
                timeout=_TIMEOUT,
                allow_redirects=False,
            )
        except _UnsafeURLError as exc:
            raise ProviderInvalidResponseError(f"Pollinations 地址未通过安全校验: {current[:100]}") from exc
        params = None  # query 只对首个 URL 生效，重定向目标自带参数
        headers = None
        if not (300 <= resp.status_code < 400):
            return resp
        location = resp.headers.get("Location")
        resp.close()
        if not location:
            raise ProviderInvalidResponseError("Pollinations 重定向缺少 Location 头")
        current = urllib.parse.urljoin(current, location)
    raise ProviderInvalidResponseError(f"Pollinations 重定向次数过多（>{_MAX_REDIRECTS}）")


def try_pollinations(prompt: str, w: int, h: int, seed: int, cfg: dict, log: Callable) -> Tuple[bytes, str]:
    """线程安全地调用 Pollinations.AI，遵守各通道的官方限速。"""
    if not cfg.get("pollinations_enabled", True):
        raise ProviderConfigError("Pollinations.AI 已在「🆓 免费配置」中关闭")
    hq_mode = bool(cfg.get("variant_hq", False))
    mode_tag = "HQ变体" if hq_mode else "标准"

    api_key = cfg.get("pollinations_key", "").strip()
    keyed = bool(api_key)
    if keyed:
        base_url, models, min_interval = _GEN_URL, (_GEN_MODELS_HQ if hq_mode else _GEN_MODELS_STD), _GEN_INTERVAL
        sw, sh = fit_size(w, h, 1280, 64, 64)
        channel = "Key 通道"
    else:
        base_url, models, min_interval = _CLASSIC_URL, [_CLASSIC_MODEL], _CLASSIC_INTERVAL
        sw, sh = _fit_area(w, h, _CLASSIC_AREA_SIDE)
        channel = "匿名"
    log(f"► Pollinations.AI（{channel}）[{mode_tag}]…")

    enc = urllib.parse.quote(prompt, safe="")
    for model in models:
        log(f"  模型: {model.split('/')[-1]}  {sw}×{sh}")
        url = base_url.format(prompt=enc)
        params = {
            "width": sw,
            "height": sh,
            "seed": seed % 2_147_483_647,
        }
        if keyed:
            params["model"] = model
        headers = {"Authorization": f"Bearer {api_key}"} if keyed else None

        result = None

        # ── 持锁范围仅限限速等待：锁释放后再发 HTTP 请求 ──────────
        # 修复：原版锁覆盖整个 HTTP 调用，导致批量 N 线程完全串行。
        # 正确做法：只在锁内等待最小间隔，锁外并发执行实际请求。
        with _POLL_LOCK:
            gap = time.time() - _LAST_DONE_TS[0]
            if gap < min_interval:
                wait = min_interval - gap
                log(f"  [Pollinations] 限速等待 {wait:.1f}s…")
                _wait(wait, cfg)
            # 预占时间槽后立即释放锁，让其他线程进入等待队列
            _LAST_DONE_TS[0] = time.time()

        # HTTP 请求在锁外执行，多线程可真正并发
        for attempt in range(1, _MAX_RETRY + 1):
            try:
                resp = _get_checked(url, params, headers)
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
                if keyed:
                    raise ProviderAuthError(
                        "Pollinations.AI 返回 401：Key 缺失或无效\n"
                        "请前往 https://enter.pollinations.ai/keys 重新生成后填入「免费接口配置」"
                    )
                log("    匿名通道返回 401，放弃…")
                break

            if sc == 402 and keyed:
                # gen 接口的 402 是余额/预算不足，等下去也不会恢复
                raise ProviderQuotaError(
                    "Pollinations.AI 余额不足（Quest 或付费余额用尽）\n请前往 https://enter.pollinations.ai 充值"
                )

            if sc in (402, 429, 503):
                # 匿名通道超限：官方返回 402/429 并带 Retry-After 说明下一个名额
                ra = resp.headers.get("Retry-After", "")
                w2 = _retry_after(ra, default=max(min_interval, 20))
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

            log(f"  ✓ Pollinations/{model.split('/')[-1]} 成功 {len(img_data) // 1024}KB")
            result = (img_data, f"Pollinations/{model.split('/')[-1]}")
            break

        # 请求完成后更新实际完成时间戳（GIL 保证 list 赋值原子性）
        _LAST_DONE_TS[0] = time.time()

        if result:
            return result

    if keyed:
        raise ProviderTransientError(
            "Pollinations.AI（Key 通道）全部模型均失败\n"
            "请检查 Key 与余额：https://enter.pollinations.ai，或换用硅基流动"
        )
    raise ProviderTransientError(
        "Pollinations.AI 匿名通道出图失败\n"
        "原因：匿名限速（每个 IP 至少间隔 45 秒，单模型、768 像素级）、服务不可用或网络异常\n"
        "填写 Pollinations Key 可走 gen.pollinations.ai（模型更多、限速更宽），或换用硅基流动"
    )
