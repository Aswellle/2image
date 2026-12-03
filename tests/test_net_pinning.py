"""DNS pinning regression tests (anti-rebinding)."""

from __future__ import annotations

import socket

import pytest

import services.providers._net as net


class _FakeResp:
    url = ""

    def close(self):
        pass


class _FakeSession:
    def __init__(self):
        self.adapters: dict = {}
        self.calls: list[dict] = []

    def mount(self, prefix, adapter):
        self.adapters[prefix] = adapter

    def get(self, url, **kwargs):
        self.calls.append(
            {
                "url": url,
                "headers": kwargs.get("headers"),
                "kwargs": kwargs,
                "adapter": self.adapters.get("https://93.184.216.34"),
            }
        )
        resp = _FakeResp()
        resp.url = url
        return resp


def test_secure_get_pins_resolved_ip_and_keeps_host(monkeypatch):
    monkeypatch.setattr(net, "resolve_public_ip", lambda host, port=443: "93.184.216.34")
    session = _FakeSession()

    resp = net.secure_get(session, "https://images.example.com/a.png", stream=False)

    call = session.calls[0]
    assert call["url"] == "https://93.184.216.34/a.png"
    assert call["headers"]["Host"] == "images.example.com"
    adapter = call["adapter"]
    assert isinstance(adapter, net._PinnedHTTPSAdapter)
    assert adapter._server_hostname == "images.example.com"
    # 非流式响应结束后临时适配器已移除，原始 URL 恢复给调用方
    assert "https://93.184.216.34" not in session.adapters
    assert resp.url == "https://images.example.com/a.png"


def test_secure_get_keeps_adapter_until_stream_closed(monkeypatch):
    monkeypatch.setattr(net, "resolve_public_ip", lambda host, port=443: "93.184.216.34")
    session = _FakeSession()

    resp = net.secure_get(session, "https://images.example.com/a.png", stream=True)

    assert "https://93.184.216.34" in session.adapters
    resp.close()
    assert "https://93.184.216.34" not in session.adapters


def test_resolve_public_ip_rejects_private_answer(monkeypatch):
    monkeypatch.setattr(
        net.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(net.UnsafeURLError):
        net.resolve_public_ip("evil.example")


def test_resolve_public_ip_rejects_mixed_answers(monkeypatch):
    monkeypatch.setattr(
        net.socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443)),
        ],
    )
    with pytest.raises(net.UnsafeURLError):
        net.resolve_public_ip("mixed.example")


def test_resolve_public_ip_prefers_ipv4(monkeypatch):
    monkeypatch.setattr(
        net.socket,
        "getaddrinfo",
        lambda *a, **k: [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("2606:2800:220:1:248:1893:25c8:1946", 443, 0, 0),
            ),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443)),
        ],
    )
    assert net.resolve_public_ip("example.com") == "93.184.216.34"


def test_secure_get_blocks_non_https_without_request():
    session = _FakeSession()
    with pytest.raises(net.UnsafeURLError):
        net.secure_get(session, "http://example.com/a.png")
    assert session.calls == []


def test_secure_get_literal_public_ip_uses_session_directly():
    session = _FakeSession()
    resp = net.secure_get(session, "https://8.8.8.8/a.png")
    assert session.calls[0]["url"] == "https://8.8.8.8/a.png"
    assert resp.url == "https://8.8.8.8/a.png"
