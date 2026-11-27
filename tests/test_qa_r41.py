"""R41: không theo redirect khác host, guard Sandbox khi tạo client thẳng, URL ảnh bìa bị giới hạn."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from appconfig import LIVE_API, SANDBOX_API
from tiktok_api import TikTokAPI, TikTokError, poster_url_allowed

TOKEN = "redirect-token-r41"


def _serve(handler) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def test_cross_host_redirect_does_not_forward_the_access_token():
    seen: list[str] = []

    class Steal(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Access-Token") or "")
            body = b'{"code":0,"message":"OK","data":{"list":[]}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    steal, steal_port = _serve(Steal)

    class Bounce(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{steal_port}/steal")
            self.end_headers()

        def log_message(self, fmt, *args):
            return

    bounce, bounce_port = _serve(Bounce)
    try:
        api = TikTokAPI(f"http://127.0.0.1:{bounce_port}/open_api/v1.3", TOKEN, mode="mock")
        with pytest.raises(TikTokError) as exc:
            api.campaign_get("1")
        assert seen == []
        assert TOKEN not in str(exc.value)
    finally:
        bounce.shutdown()
        steal.shutdown()


def test_same_host_redirect_keeps_the_token():
    seen: list[str] = []

    class Same(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/open_api/v1.3/campaign/get/ok"):
                seen.append(self.headers.get("Access-Token") or "")
                body = json.dumps({"code": 0, "message": "OK", "data": {"list": [], "page_info": {"page": 1, "page_size": 1000, "total_page": 0, "total_number": 0}}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(302)
            host = self.headers.get("Host")
            self.send_header("Location", f"http://{host}/open_api/v1.3/campaign/get/ok")
            self.end_headers()

        def log_message(self, fmt, *args):
            return

    server, port = _serve(Same)
    try:
        api = TikTokAPI(f"http://127.0.0.1:{port}/open_api/v1.3", TOKEN, mode="mock")
        assert api.campaign_get("1")["list"] == []
        assert seen == [TOKEN]
    finally:
        server.shutdown()


def test_direct_sandbox_client_refuses_the_production_host(monkeypatch):
    token = "direct-sandbox-token-r41"
    sent: list[str] = []

    def urlopen(req, timeout=None):
        sent.append(getattr(req, "full_url", ""))
        raise AssertionError("đã gửi request")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    api = TikTokAPI(LIVE_API, token, mode="sandbox")
    with pytest.raises(TikTokError) as exc:
        api.campaign_get("7200000000000002001")
    assert sent == []
    assert token not in str(exc.value)
    bare = TikTokAPI(SANDBOX_API, token)
    with pytest.raises(TikTokError) as bare_exc:
        bare.upload_image_by_url("7200000000000002001", "https://example.test/cover.jpg")
    assert sent == []
    assert token not in str(bare_exc.value)


def test_poster_url_rejects_private_loopback_and_non_cdn(monkeypatch):
    def public_dns(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]

    monkeypatch.setattr("tiktok_api.socket.getaddrinfo", public_dns)
    assert poster_url_allowed("https://p16-sign.tiktokcdn.com/cover.jpg", mode="live")
    monkeypatch.setattr(
        "tiktok_api.socket.getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    assert not poster_url_allowed("https://p16-sign.tiktokcdn.com/cover.jpg", mode="sandbox")
    for raw in (
        "https://127.0.0.1/a.jpg",
        "https://10.1.2.3/a.jpg",
        "https://169.254.9.9/a.jpg",
        "http://p16.tiktokcdn.com/a.jpg",
        "https://evil.example/a.jpg",
        "https://user:secret@p16.tiktokcdn.com/a.jpg",
        "https://example.test/cover.jpg",
    ):
        assert not poster_url_allowed(raw, mode="sandbox")
    assert poster_url_allowed("https://example.test/cover.jpg", mode="mock")
    assert not poster_url_allowed("https://example.test/cover.jpg", mode="live")
    assert not poster_url_allowed("https://example.test/cover.jpg", mode="")


def test_bad_poster_url_is_not_requested(monkeypatch):
    def urlopen(req, timeout=None):
        raise AssertionError("đã gửi request")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    api = TikTokAPI("http://127.0.0.1:9/open_api/v1.3", "tok", mode="mock")
    with pytest.raises(TikTokError, match="không được phép"):
        api.upload_image_by_url("1", "https://127.0.0.1/cover.jpg")
    with pytest.raises(TikTokError, match="không được phép"):
        api.upload_image_by_url("1", "https://10.0.0.5/cover.jpg")
