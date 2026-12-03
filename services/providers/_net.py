"""
services/providers/_net.py — 共享 HTTP 工具
──────────────────────────────────────────
集中管理所有 provider 共用的网络原语，避免跨全部 provider 文件的重复代码。

提供：
  get_session()        — 每线程独立 Session（连接池 + HTTP keep-alive）
  SESSION              — 兼容别名（主线程 Session，仅旧代码/测试使用）
  validate_image_url() — 基于 DNS 解析的 SSRF 防护（替代各文件的 _validate_image_url）
  safe_error_text()    — 从 API 响应中提取安全错误文本
"""

import ipaddress
import socket
import threading
from urllib.parse import urlparse

import requests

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


def mark_billed() -> None:
    """标记当前线程的 provider 尝试已发出可能计费的请求。"""
    _billing_state.sent = True


def reset_billed() -> None:
    """每次 provider 尝试开始时清除标记。"""
    _billing_state.sent = False


def was_billed() -> bool:
    """当前 provider 尝试是否已发出可能计费的请求。"""
    return bool(getattr(_billing_state, "sent", False))


def _new_session() -> requests.Session:
    sess = requests.Session()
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
            ip = ipaddress.ip_address(sockaddr[0])
            # 处理 IPv4-mapped IPv6（::ffff:169.254.x.x）
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
                or ip.is_unspecified
                # is_global 覆盖 CGNAT 100.64.0.0/10 等非公网段：
                # 这些地址在 Python 的 is_private 里仍是 False。
                or not ip.is_global
            ):
                return False
    except Exception:
        return False  # 任何解析异常都拒绝（fail-closed）
    return True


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

    return bounded_download(url, session=get_session())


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
    """从 API 响应中提取安全错误文本，避免泄露原始响应体。"""
    try:
        body = resp.json()
        err = body.get("error", {})
        if isinstance(err, dict):
            return err.get("message", "") or str(err)[:150]
        if isinstance(err, str):
            return err[:150]
        return body.get("message", "") or str(body)[:150]
    except Exception:
        # 非 JSON 响应（text/plain 等）也保留供应商给出的具体原因，
        # 否则结构化日志里只剩 "HTTP 429" 这类空壳
        text = (getattr(resp, "text", "") or "").strip()
        return text[:150] if text else f"HTTP {getattr(resp, 'status_code', '?')}"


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
    提交-轮询任务立即中断，而不是空转到各自超时。
    """
    check = cfg.get("_cancel_check") if isinstance(cfg, dict) else None
    if check:
        check()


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
