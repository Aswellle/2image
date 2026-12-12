"""
services/generation/downloader.py — Bounded secure image download
─────────────────────────────────────────────────────────────────
Replaces the old ``safe_get_image()`` in ``_net.py`` with:
  - Max byte cap (streaming, not buffered)
  - Content-Type allowlist
  - Connect/read timeouts
  - SSRF redirect validation
  - Cancellation/deadline hooks
"""

from __future__ import annotations

import logging
from typing import Callable

import requests

from services.generation.cancellation import CancellationToken, Deadline
from services.generation.errors import (
    DeadlineExceeded,
    GenerationCancelled,
    ProviderInvalidResponseError,
    ProviderPayloadTooLargeError,
    ProviderTransientError,
)
from services.providers._net import UnsafeURLError, get_session, secure_get

log = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
}
CHUNK_SIZE = 64 * 1024
MAX_REDIRECT_HOPS = 5
CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 30.0


def bounded_download(
    url: str,
    session: requests.Session | None = None,
    token: CancellationToken | None = None,
    deadline: Deadline | None = None,
    max_bytes: int = MAX_IMAGE_BYTES,
    allowed_types: set[str] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> bytes:
    """
    Download an image URL with full safety bounds.

    Raises:
        ProviderInvalidResponseError  — bad content-type or URL
        ProviderPayloadTooLargeError  — exceeds max_bytes
        ProviderTransientError        — network/timeout
        GenerationCancelled           — user cancelled
        DeadlineExceeded              — deadline reached
    """
    if allowed_types is None:
        allowed_types = ALLOWED_IMAGE_TYPES

    sess = session or get_session()

    try:
        resp = _follow_redirects(sess, url, token, deadline)
    except requests.Timeout as exc:
        raise ProviderTransientError(f"Download timeout: {exc}") from exc
    except requests.ConnectionError as exc:
        raise ProviderTransientError(f"Connection failed: {exc}") from exc
    except (GenerationCancelled, DeadlineExceeded, ProviderInvalidResponseError, ProviderPayloadTooLargeError):
        raise
    except Exception as exc:
        raise ProviderTransientError(f"Download failed: {exc}") from exc

    # 响应体（含流式读取）处理完后必须关闭，错误路径也不例外
    try:
        resp.raise_for_status()

        # Validate content-type
        content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
        if content_type and content_type not in allowed_types:
            raise ProviderInvalidResponseError(f"Unsupported content type: {content_type}")

        # Check Content-Length header first. 上游可能返回畸形头
        # （空串/非数字/负数），不能让 int() 的 ValueError 逃逸成
        # 可重试的 transient —— 此时图片请求已经计费。
        length = resp.headers.get("Content-Length")
        if length:
            try:
                declared = int(length)
            except (TypeError, ValueError):
                declared = None
            if declared is not None and declared > max_bytes:
                raise ProviderPayloadTooLargeError(f"Content-Length {length} exceeds max {max_bytes}")

        # Stream with size cap
        data = bytearray()
        for chunk in resp.iter_content(CHUNK_SIZE):
            if token:
                token.throw_if_cancelled()
            if deadline:
                deadline.assert_alive()
            if chunk:
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ProviderPayloadTooLargeError(f"Download exceeded {max_bytes} bytes")
    except requests.Timeout as exc:
        raise ProviderTransientError(f"Read timeout: {exc}") from exc
    except requests.HTTPError as exc:
        # 图片地址过期/被拒（403/404）不是「API Key 无效」：生成请求此刻
        # 已经成功并计费，按鉴权失败处理会弹配置窗把用户引向错误方向
        status = getattr(exc.response, "status_code", None) or 0
        detail = f"Image download failed: HTTP {status}"
        if status == 429 or status >= 500:
            raise ProviderTransientError(detail) from exc
        raise ProviderInvalidResponseError(detail) from exc
    except requests.ConnectionError as exc:
        raise ProviderTransientError(f"Connection lost while reading: {exc}") from exc
    except (GenerationCancelled, DeadlineExceeded, ProviderInvalidResponseError, ProviderPayloadTooLargeError):
        raise
    finally:
        try:
            resp.close()
        except Exception:
            pass  # 释放连接失败不能盖掉真正的错误

    if not data:
        raise ProviderInvalidResponseError("Empty image response")

    if log_cb:
        log_cb(f"Downloaded {len(data) // 1024} KB from {url[:60]}…")

    return bytes(data)


def _follow_redirects(
    session: requests.Session,
    url: str,
    token: CancellationToken | None,
    deadline: Deadline | None,
):
    """Follow redirects with per-hop SSRF validation and DNS pinning."""
    current_url = url
    for hop in range(MAX_REDIRECT_HOPS + 1):
        if token:
            token.throw_if_cancelled()
        if deadline:
            deadline.assert_alive()

        try:
            resp = secure_get(
                session,
                current_url,
                stream=True,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                allow_redirects=False,
            )
        except UnsafeURLError as exc:
            raise ProviderInvalidResponseError(f"Redirect to unsafe URL blocked: {current_url[:100]}") from exc

        if not (300 <= resp.status_code < 400):
            return resp

        location = resp.headers.get("Location")
        if not location:
            resp.close()
            raise ProviderInvalidResponseError("Redirect with no Location header")

        from urllib.parse import urlparse

        parsed = urlparse(location)
        if not parsed.scheme:
            # Relative redirect — resolve against current URL
            from urllib.parse import urljoin

            current_url = urljoin(current_url, location)
        else:
            current_url = location

        # 中间跳响应必须关闭，重定向链长时才不泄漏连接
        resp.close()

    raise ProviderInvalidResponseError(f"Too many redirects (>{MAX_REDIRECT_HOPS})")
