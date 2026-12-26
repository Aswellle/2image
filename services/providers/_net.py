"""
services/providers/_net.py — 共享 HTTP 工具
──────────────────────────────────────────
集中管理所有 provider 共用的网络原语，避免跨全部 provider 文件的重复代码。

提供：
  get_session()        — 每线程独立 Session（连接池 + HTTP keep-alive）
  SESSION              — 兼容别名（主线程 Session，仅旧代码/测试使用）
  set_job_deadline()   — 任务截止时间：等待与单次请求都不越过它
  validate_image_url() — 基于 DNS 解析的 SSRF 防护（替代各文件的 _validate_image_url）
  resolve_public_ip()  — 解析并返回一个已校验的公网 IP（DNS pinning）
  secure_get()         — 固定解析结果的 GET（防 DNS rebinding）
  safe_error_text()    — 从 API 响应中提取安全错误文本
"""

import ipaddress
import math
import socket
import threading
import time
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

# ── Thread-local Session（NET-004）────────────────────────────────
# requests.Session 并非线程安全（cookie jar / 连接池状态共享），
# 每个 worker 线程持有独立 Session，连接池参数保持一致。
_thread_local = threading.local()

# ── 计费请求标记（付费接口防重复扣费）──────────────────────────
# 付费/商业接口的 POST 一旦发出，即使客户端超时或响应解析失败，
# 服务端也可能已经生成并计费。provider 在发出计费请求前调用
# mark_billed()，image_service 的包装层据此关闭 orchestrator 重试，
# 避免一次生成被重复提交、重复扣费。thread-local 保证批量并发
# 线程之间互不串扰，每次 provider 尝试前由包装层 reset。
_billing_state = threading.local()


def set_billing_hook(hook) -> None:
    """包装层在每次尝试前挂上、结束后摘掉的事件钩子（thread-local）。

    钩子收到 ``"send"``：一笔可能计费的请求即将发出（预算在这里预占），
    拒绝时抛出，请求不会发出；收到 ``"reject"``：这笔请求被服务端拒收。
    """
    _billing_state.hook = hook


def mark_billed() -> None:
    """标记当前线程的 provider 尝试已发出可能计费的请求。

    先经过事件钩子：预算不够时钩子抛出，这一笔请求就不会发出。
    """
    hook = getattr(_billing_state, "hook", None)
    if hook is not None:
        hook("send")
    _billing_state.sent = True


def reset_billed() -> None:
    """清除计费标记：每次 provider 尝试开始时，以及服务端以 429 拒收请求时。

    拒收的请求没有被受理，也就没有计费；不清除的话，包装层会把「全部
    尝试都被限速」当成已计费的失败，编排层直接放弃重试。
    """
    _billing_state.sent = False
    hook = getattr(_billing_state, "hook", None)
    if hook is not None:
        hook("reject")


def was_billed() -> bool:
    """当前 provider 尝试是否已发出可能计费的请求。"""
    return bool(getattr(_billing_state, "sent", False))


# ── 任务截止时间（thread-local）──────────────────────────────────
# 编排层在 run() 期间挂上本线程当前任务的 Deadline。接口内部的轮询等待、
# 限速退避和每一次 HTTP 请求都以它为上限：否则截止时间只在编排层
# 「换接口 / 重试」的间隙才被检查，轮询类接口单次仍会跑满 4–6 分钟。
_job_state = threading.local()

# 剩余时间已经很短时给请求的下限：几十毫秒的超时只会让本来能秒回的
# 请求必然失败，不如给足半秒——结果赶在截止前回来就照常交付
MIN_REQUEST_TIMEOUT = 0.5


def set_job_deadline(deadline) -> None:
    """登记 / 清除本线程当前任务的截止时间（编排层在 run() 首尾调用）。"""
    _job_state.deadline = deadline


def job_deadline():
    """本线程当前任务的 Deadline；不在任务里（或任务已结束）时为 None。"""
    return getattr(_job_state, "deadline", None)


def job_seconds_left() -> float | None:
    """本线程当前任务的剩余秒数；没有任务截止时间时返回 None。"""
    deadline = job_deadline()
    if deadline is None:
        return None
    return max(0.0, float(deadline.remaining()))


def _raise_if_past_deadline(where: str) -> None:
    """任务截止时间已到：抛 DeadlineExceeded。

    这不是接口的失败——包装层与编排层原样放行，不计健康度、不退避重试。
    """
    deadline = job_deadline()
    if deadline is not None and deadline.is_expired():
        from services.generation.errors import DeadlineExceeded

        raise DeadlineExceeded(f"Job deadline reached ({where})")


def _cap_timeout(timeout, left: float):
    """把单次请求的超时压到不超过 ``left`` 秒（下限见 MIN_REQUEST_TIMEOUT）。"""
    cap = max(left, MIN_REQUEST_TIMEOUT)
    if isinstance(timeout, (tuple, list)):
        return tuple(cap if part is None else min(float(part), cap) for part in timeout)
    if timeout is None:
        return cap
    return min(float(timeout), cap)


class _JobAwareSession(requests.Session):
    """本线程有任务截止时间时，单次请求不会越过它。

    ``timeout``（连接 / 读超时）被压到任务的剩余时间之内；已经到点则
    不再发出请求。读超时按「两次收包的间隔」计，响应体慢速滴答时仍可能
    超过上限——流式下载另有逐块的截止检查（services.generation.downloader）。
    """

    def request(self, method, url, **kwargs):
        left = job_seconds_left()
        if left is not None:
            _raise_if_past_deadline("before request")
            kwargs["timeout"] = _cap_timeout(kwargs.get("timeout"), left)
        return super().request(method, url, **kwargs)


def _new_session() -> requests.Session:
    sess = _JobAwareSession()
    adapter = requests.adapters.HTTPAdapter(pool_connections=6, pool_maxsize=12, max_retries=0)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


def get_session() -> requests.Session:
    """返回当前线程的 Session（惰性创建）。"""
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = _new_session()
        _thread_local.session = sess
    return sess


# 向后兼容：旧代码直接 import SESSION。主线程（UI/测试）用它；
# provider 代码应改用 get_session()。
SESSION = _new_session()


class UnsafeURLError(ValueError):
    """URL 未通过 SSRF 校验（不可解析、非 HTTPS 或指向非公网地址）。"""


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """IP 是否属于可公开访问的地址段（含 IPv4-mapped IPv6 归一化）。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        # is_global 覆盖 CGNAT 100.64.0.0/10 等非公网段：
        # 这些地址在 Python 的 is_private 里仍是 False。
        or not ip.is_global
    )


def validate_image_url(url: str) -> bool:
    """
    SSRF 防护：验证图片 URL 是否安全可下载。

    修复原 _validate_image_url 的逻辑漏洞：
    - 原版对 DNS 主机名调用 ipaddress.ip_address() 会抛 ValueError，
      被 except 吞掉后直接 return True，导致所有 DNS 名称（含内网域名）均通过。
    - 新版先通过 getaddrinfo 解析主机名，对每个解析结果进行 IP 范围检查，
      解析失败则拒绝（fail-closed）。

    拦截场景：
    - http:// / ftp:// 等非 HTTPS URL
    - 127.0.0.1、::1 等 loopback
    - 10.x、172.16-31.x、192.168.x 等私有 IP
    - 169.254.x.x 链路本地（含云元数据端点）
    - metadata.google.internal 等可解析到内网的 DNS 名称
    - IPv4-mapped IPv6（::ffff:169.254.169.254）
    - 无法解析的主机名（fail-closed）

    注意：本函数只做「解析时刻」校验，解析与真正连接之间仍有 DNS
    rebinding 窗口；下载请使用 secure_get()，它会把连接固定到校验过的 IP。
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        host = parsed.hostname
        port = parsed.port or 443
        try:
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            return False  # 无法解析 → 拒绝
        for *_, sockaddr in infos:
            if not _is_public_ip(ipaddress.ip_address(sockaddr[0])):
                return False
    except Exception:
        return False  # 任何解析异常都拒绝（fail-closed）
    return True


def resolve_public_ip(host: str, port: int = 443) -> str:
    """解析主机名并返回一个已校验的公网 IP。

    所有解析结果都必须是公网地址（任一结果指向内网即拒绝）；返回第一个
    结果供调用方固定连接。解析失败或结果不安全时抛 ``UnsafeURLError``。
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"无法解析主机名: {host}") from exc
    if not infos:
        raise UnsafeURLError(f"主机名无解析结果: {host}")
    addresses = []
    for *_, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if not _is_public_ip(ip):
            raise UnsafeURLError(f"主机名解析到非公网地址: {host} -> {sockaddr[0]}")
        addresses.append(ip)
    # 优先 IPv4：避免在无 IPv6 出口的机器上固定到不可达的 AAAA
    preferred = [ip for ip in addresses if ip.version == 4] or addresses
    return str(preferred[0])


class _PinnedHTTPSAdapter(HTTPAdapter):
    """连接到固定 IP，但用原主机名做 Host/SNI/证书校验的适配器。"""

    def __init__(self, server_hostname: str) -> None:
        self._server_hostname = server_hostname
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        kwargs["server_hostname"] = self._server_hostname
        kwargs["assert_hostname"] = self._server_hostname
        super().init_poolmanager(*args, **kwargs)


def _pinned_netloc(ip: str, port: int) -> str:
    host = f"[{ip}]" if ":" in ip else ip
    return host if port == 443 else f"{host}:{port}"


def secure_get(session: requests.Session, url: str, **kwargs):
    """GET with DNS pinning（防 DNS rebinding）。

    解析一次主机名并把所有解析结果校验为公网地址，然后让请求直接连接
    该 IP；URL 的 Host 头与 TLS SNI/证书校验仍使用原主机名。这样即使
    解析与连接之间 DNS 被改写，也不会连到内网地址。

    非 HTTPS、带用户信息或解析到非公网地址时抛 ``UnsafeURLError``。
    固定连接按 IP 挂载临时适配器，响应关闭后恢复原适配器。重定向始终
    关闭（``allow_redirects=False``），由调用方逐跳校验后重新固定。
    """
    kwargs["allow_redirects"] = False
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise UnsafeURLError(f"仅允许 HTTPS URL: {url[:100]}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URL 不允许携带用户信息")
    host = parsed.hostname
    port = parsed.port or 443
    try:
        ipaddress.ip_address(host)
        literal_ip = True
    except ValueError:
        literal_ip = False
    if literal_ip:
        # 字面 IP 不存在 rebinding 窗口，按既有规则校验后直接请求
        if not validate_image_url(url):
            raise UnsafeURLError(f"URL 未通过安全检查: {url[:100]}")
        return session.get(url, **kwargs)

    ip = resolve_public_ip(host, port)
    netloc = _pinned_netloc(ip, port)
    pinned_url = parsed._replace(netloc=netloc).geturl()
    ascii_host = host
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Host"] = ascii_host if port == 443 else f"{ascii_host}:{port}"

    key = f"https://{netloc}"
    adapter = _PinnedHTTPSAdapter(ascii_host)
    previous = session.adapters.get(key)
    session.mount(key, adapter)

    def _restore():
        if previous is None:
            session.adapters.pop(key, None)
        else:
            session.mount(key, previous)

    try:
        resp = session.get(pinned_url, headers=headers, **kwargs)
    except Exception:
        _restore()
        raise
    # 调用方（重定向/白名单/日志）继续按原始 URL 处理
    resp.url = url
    if not kwargs.get("stream"):
        _restore()  # 非流式响应已读完，可立即恢复适配器
    else:
        original_close = resp.close

        def _close():
            try:
                original_close()
            finally:
                _restore()

        resp.close = _close
    return resp


def safe_get_image(url: str, timeout: int = 60) -> bytes:
    """
    Securely download an image URL with SSRF protection.

    Delegates to bounded_download() which enforces:
      - Streaming download with 25 MB size cap
      - Content-Type allowlist validation
      - Per-chunk connect/read timeouts
      - SSRF redirect validation at each hop
      - Cancellation/deadline hooks (when provided)

    This function retains its original signature for backward
    compatibility with all 17 provider files that call it.
    The ``timeout`` parameter is accepted but bounded_download
    uses its own granular (per-chunk) timeouts instead.
    """
    # Deferred import avoids circular dependency:
    # providers._net → generation.downloader → providers._net
    from services.generation.downloader import bounded_download

    # 本线程有任务在跑时，流式读取的每一块都受任务截止时间约束
    return bounded_download(url, session=get_session(), deadline=job_deadline())


def normalize_reference_image(data: bytes) -> tuple[bytes, str]:
    """Return ``(bytes, mime)`` for inline/base64 reference-image APIs.

    PNG / JPEG / WebP pass through unchanged; other decodable formats
    (BMP/GIF/TIFF/...) are converted to PNG so the declared MIME always
    matches the bytes.  Raises ``ValueError`` when the data is not a
    decodable image.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue(), "image/png"
    except Exception as exc:
        raise ValueError(f"参考图转码失败：{exc}") from exc


def safe_error_text(resp) -> str:
    """从 API 响应中提取安全错误文本，避免泄露原始响应体。

    截取 150 字符并脱敏：响应体可能回显带 ``?key=`` 的请求地址。
    """
    try:
        body = resp.json()
        err = body.get("error", {})
        if isinstance(err, dict):
            text = err.get("message", "") or str(err)[:150]
        elif isinstance(err, str):
            text = err[:150]
        else:
            text = body.get("message", "") or str(body)[:150]
    except Exception:
        # 非 JSON 响应（text/plain 等）也保留供应商给出的具体原因，
        # 否则结构化日志里只剩 "HTTP 429" 这类空壳
        raw = getattr(resp, "text", "") or ""
        text = raw[:150] if isinstance(raw, str) and raw.strip() else f"HTTP {getattr(resp, 'status_code', '?')}"
    if not isinstance(text, str):  # 响应字段不是字符串时统一转成文本再脱敏
        text = str(text)[:150]
    return redact_url_secrets(text)


def raise_provider_error(
    provider: str,
    status: int | None = None,
    detail: str = "",
    kind: str | None = None,
) -> None:
    """Provider 层统一抛错出口（NET-ERR-001）。

    status 非空 → 按 HTTP 状态归类；否则按 kind 显式指定
    （config / rate_limit / quota / invalid_response / transient）。
    抛出 ``ProviderError`` 家族（ValueError 子类）——旧契约的
    except ValueError 链照常兜底，orchestrator 按 ``.code``
    做重试/回退决策，不再依赖错误字符串嗅探。

    ``.provider`` 始终填充（UI 弹窗与结构化日志标注失败来源），
    ``.next_step`` 按错误码自动携带（用户下一步指引）。
    """
    from services.generation.errors import (
        ProviderConfigError,
        ProviderInvalidResponseError,
        ProviderQuotaError,
        ProviderRateLimitError,
        ProviderTransientError,
        classify_http_error,
    )

    msg = f"{provider}: {detail}" if detail else provider
    err: Exception
    if kind == "config":
        err = ProviderConfigError(msg)
    elif kind == "rate_limit":
        err = ProviderRateLimitError(msg)
    elif kind == "quota":
        err = ProviderQuotaError(msg)
    elif kind == "invalid_response":
        err = ProviderInvalidResponseError(msg)
    elif kind == "transient":
        err = ProviderTransientError(msg)
    elif status:
        err = classify_http_error(status, msg)
    else:
        err = ProviderTransientError(msg)
    err.provider = provider
    raise err


def raise_for_response(resp, provider: str) -> None:
    """HTTP 非 2xx 的标准出口：按状态码归类抛出类型化 ProviderError。"""
    raise_provider_error(provider, status=resp.status_code, detail=safe_error_text(resp))


def raise_if_cancelled(cfg) -> None:
    """轮询供应商的取消通道：cfg["_cancel_check"] 由调度器注入。

    用户取消时抛 GenerationCancelled，让最长可达 6 分钟的
    提交-轮询任务立即中断，而不是空转到各自超时。任务截止时间
    （见 set_job_deadline）同样在这里检查：到点即抛 DeadlineExceeded。
    """
    check = cfg.get("_cancel_check") if isinstance(cfg, dict) else None
    if check:
        check()
    _raise_if_past_deadline("between polls")


# 退避/限速等待的本地硬上限（秒）。Retry-After 来自服务端，未设上限时
# 一个异常值（如 3600）会把后台线程挂住数小时，取消按钮也打断不了。
MAX_RETRY_WAIT = 60.0


def retry_after_seconds(value, default: float = 10.0, cap: float = MAX_RETRY_WAIT) -> float:
    """把 ``Retry-After`` 解析成有上限的等待秒数。

    只接受纯数字秒数；缺失、非法、负数或非有限值一律回落到 ``default``，
    最终夹在 ``[0, cap]`` 内。
    """
    fallback = min(max(float(default), 0.0), cap)
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(seconds) or seconds < 0:
        return fallback
    return min(seconds, cap)


def wait_before_retry(seconds: float, cfg=None) -> None:
    """退避/轮询等待：用户取消时立即中断（抛 ``GenerationCancelled``）。

    调度器把取消令牌的 ``wait`` 注入 ``cfg["_cancel_wait"]``；等待期间
    取消会立刻返回 True，而不是让 30s 的限速退避把取消请求拖到结束。
    本线程有任务截止时间时，一次等待不会越过它：睡到点即抛
    ``DeadlineExceeded``；完全落在剩余时间之内的短等待不受影响。
    """
    raise_if_cancelled(cfg)
    seconds = max(0.0, float(seconds))
    waiter = cfg.get("_cancel_wait") if isinstance(cfg, dict) else None
    deadline = job_deadline()
    if deadline is not None and seconds >= deadline.remaining():
        _wait_until_deadline(deadline, waiter)
    _sleep(seconds, waiter)


def _sleep(seconds: float, waiter) -> None:
    """退避 / 轮询等待；``waiter`` 是取消令牌的 ``wait``，取消会立刻打断它。"""
    from services.generation.errors import GenerationCancelled

    if callable(waiter):
        if waiter(seconds):
            raise GenerationCancelled("Job cancelled by user")
    else:
        time.sleep(seconds)


def _wait_until_deadline(deadline, waiter) -> None:
    """一直睡到任务截止时间（``remaining()`` 归零），到点抛 ``DeadlineExceeded``。

    按剩余时间反复入睡而不是只睡一次：取剩余时间与开始入睡之间总有
    几毫秒的间隙，只睡一次往往在截止前一丝醒来。
    """
    while True:
        left = float(deadline.remaining())
        if left <= 0:
            _raise_if_past_deadline("while waiting")
            return
        _sleep(left, waiter)


# URL 查询串脱敏的实现放在 services.logger（日志通道的最后一道防线，
# 且不能反向依赖 providers 包）；这里保留同名导出供 provider 与测试使用
from services.logger import redact_url_secrets


def redact_secrets(text: str, secrets=()) -> str:
    """日志/错误文本脱敏：URL 查询串里的凭证参数 + 调用方已知的具体密钥值。

    供应商的错误信息偶尔会回显请求里带的 Key（如「Invalid API key: sk-…」），
    这种形式没有固定格式，只能按值匹配：调用方把本次配置里的密钥值传进来，
    命中即替换为掩码。
    """
    if not text:
        return text
    for secret in secrets:
        if secret and len(secret) >= 8 and secret in text:
            text = text.replace(secret, "***")
    return redact_url_secrets(text)


def fit_size(w: int, h: int, max_side: int, step: int, min_side: int) -> tuple[int, int]:
    """把请求尺寸等比缩放到接口可接受的范围，并尽量保持宽高比。

    长边超过 ``max_side`` 时按同一比例缩放两边，再各自对齐到 ``step``
    的倍数（四舍五入）。分别钳制每一边会把 1920×1080 压成 1024×1024，
    用户选定的宽高比被静默丢弃。
    """
    w = max(1, int(w))
    h = max(1, int(h))
    step = max(1, int(step))
    scale = min(1.0, max_side / max(w, h))

    def snap(value: float) -> int:
        aligned = int(value * scale / step + 0.5) * step
        # 夹到上下限后仍须是 step 的倍数：上限本身可能不对齐（如 1440）
        if aligned > max_side:
            aligned = (max_side // step) * step
        if aligned < min_side:
            aligned = ((min_side + step - 1) // step) * step
        return aligned

    return snap(w), snap(h)


def fit_area(w: int, h: int, max_area_side: int, step: int = 16, min_side: int = 16) -> tuple[int, int]:
    """把请求尺寸等比缩进 ``max_area_side``² 的像素面积上限，边长对齐到 ``step``。

    有些接口按像素面积（或 512 的 tile 数）限制与计费，只卡长边会让
    1280×1280 这类方图超限。缩放后取整可能略微超出上限，从长边退档。
    """
    w, h = max(1, int(w)), max(1, int(h))
    step = max(1, int(step))
    min_side = max(step, int(min_side))
    if w * h > max_area_side * max_area_side:
        scale = (max_area_side * max_area_side / (w * h)) ** 0.5
        w, h = int(w * scale + 0.5), int(h * scale + 0.5)
    short, long_ = min(w, h), max(w, h)
    short = max(min_side, int(short / step + 0.5) * step)
    long_ = max(min_side, int(long_ / step + 0.5) * step)
    while short * long_ > max_area_side * max_area_side and long_ > short:
        long_ -= step
    return (long_, short) if w >= h else (short, long_)


def nearest_aspect_ratio(w: int, h: int, allowed: tuple[str, ...]) -> str:
    """从 ``"16:9"`` 这类 ``宽:高`` 枚举里取与请求比例最接近的一项。"""
    target = max(1, int(w)) / max(1, int(h))

    def distance(ratio: str) -> float:
        rw, rh = (float(part) for part in ratio.split(":", 1))
        return abs(rw / rh - target)

    return min(allowed, key=distance)


def read_bounded(resp, max_bytes: int = 25 * 1024 * 1024) -> bytes:
    """限长读取直接返回图片二进制的响应，防止异常上游耗尽内存。

    超限必须抛类型化的 ProviderPayloadTooLargeError：普通 ValueError 会被
    包装层归类为可重试的 transient，导致已经计费的 POST 被重复提交。
    """
    from services.generation.errors import ProviderPayloadTooLargeError

    data = bytearray()
    for chunk in resp.iter_content(64 * 1024):
        if chunk:
            data.extend(chunk)
            if len(data) > max_bytes:
                raise ProviderPayloadTooLargeError(f"图片响应超过 {max_bytes // (1024 * 1024)}MB 上限")
    return bytes(data)
