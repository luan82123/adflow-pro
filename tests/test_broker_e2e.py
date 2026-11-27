"""wrangler dev --local + mock TikTok + the app in oauth_mode=broker. No real secrets."""

import base64
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

import app as app_module
from license import check_license, issue_token

ROOT = Path(__file__).resolve().parents[1]
BROKER = ROOT / "broker"
WRANGLER = BROKER / "node_modules" / ".bin" / "wrangler"


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.mark.skipif(not WRANGLER.is_file(), reason="wrangler is not installed")
def test_wrangler_local_broker_round_trip(app, client, mock_port, monkeypatch):
    store = app.extensions["adflow"]["store"]
    private = Ed25519PrivateKey.generate()
    public_pem = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    signing = Ed25519PrivateKey.generate()
    broker_pem = signing.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    broker_pkcs8 = base64.b64encode(
        signing.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    ).decode("ascii")
    hmac_key = base64.b64encode(os.urandom(32)).decode("ascii")
    app_secret = "e2e-app-secret-" + base64.b64encode(os.urandom(9)).decode("ascii")
    iid = store.installation_id()
    store.save_license(
        issue_token(
            private,
            {"v": 1, "tier": "pro", "exp": 0, "installation_id": iid, "features": ["oauth", "accounts"], "customer": "e2e"},
        )
    )

    def wrapped(token, _public_key, **kwargs):
        return check_license(token, private.public_key(), **kwargs)

    monkeypatch.setattr(app_module, "check_license", wrapped)
    port = _free_port()
    config_path = BROKER / ".e2e.wrangler.toml"
    dev_vars = BROKER / ".dev.vars"
    previous = dev_vars.read_text(encoding="utf-8") if dev_vars.exists() else None
    config_path.write_text(
        "\n".join(
            [
                'name = "adflow-broker"',
                'main = "dist-deploy/worker.mjs"',
                'compatibility_date = "2026-03-10"',
                "",
                "[vars]",
                'TIKTOK_APP_ID = "e2e-app"',
                f'TIKTOK_AUTH_BASE = "http://127.0.0.1:{mock_port}/portal/auth"',
                f'TIKTOK_API_BASE = "http://127.0.0.1:{mock_port}/open_api/v1.3"',
                'TIKTOK_REDIRECT_URI = ""',
                'LICENSE_PUBLIC_KEY = """' + public_pem.strip() + '"""',
                'REVOKED_LICENSES = "[]"',
                'PORT_MIN = "1024"',
                'PORT_MAX = "65535"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    dev_vars.write_text(
        f"TIKTOK_APP_SECRET={app_secret}\nSTATE_HMAC_KEY={hmac_key}\nBROKER_SIGNING_KEY={broker_pkcs8}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MOCK_APP_SECRET", app_secret)
    monkeypatch.setenv("ADFLOW_BROKER_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("ADFLOW_BROKER_PUBLIC_KEY", broker_pem)
    store.set_setting("oauth_mode", "broker")
    log: list[str] = []
    proc = subprocess.Popen(
        [str(WRANGLER), "dev", "--local", "--port", str(port), "--ip", "127.0.0.1", "--config", config_path.name],
        cwd=BROKER,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert proc.stdout is not None
        deadline = time.time() + 45
        ready = False
        while time.time() < deadline:
            line = proc.stdout.readline()
            if line:
                log.append(line)
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.4) as resp:
                    body = resp.read().decode("utf-8")
                assert '"app_id_configured":true' in body
                ready = True
                break
            except Exception:
                time.sleep(0.1)
        if not ready:
            raise RuntimeError("wrangler did not become ready\n" + "".join(log[-40:]))
        started = client.get("/auth", follow_redirects=False)
        assert started.status_code == 302
        authorize = started.headers["Location"]
        with urllib.request.urlopen(authorize, timeout=5) as page:
            html = page.read().decode("utf-8")
        auth_code = re.search(r'name="auth_code" value="([^"]+)"', html)
        state = re.search(r'name="state" value="([^"]+)"', html)
        assert auth_code and state
        callback = f"http://127.0.0.1:{port}/oauth/callback?auth_code={urllib.parse.quote(auth_code.group(1))}&state={urllib.parse.quote(state.group(1))}"
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            opener.open(callback, timeout=10)
            raise AssertionError("callback should redirect")
        except urllib.error.HTTPError as exc:
            assert exc.code == 302
            location = exc.headers.get("Location") or ""
        parsed = urllib.parse.urlsplit(location)
        query = urllib.parse.parse_qs(parsed.query)
        assert parsed.path == "/broker/finish"
        done = client.get("/broker/finish?" + urllib.parse.urlencode({key: query[key][0] for key in ("r", "sig", "n")}), follow_redirects=True)
        assert done.status_code == 200
        saved = store.read_token()
        assert saved.startswith("mock-token-")
        assert saved not in store.token_ciphertext()
        text = "".join(log)
        assert app_secret not in text
        assert saved not in text
        assert auth_code.group(1) not in text
        client.get("/settings")
        with client.session_transaction() as sess:
            csrf = sess["csrf"]
        cleared = client.post("/connections/1/delete", data={"csrf": csrf}, follow_redirects=True)
        assert store.read_token() == ""
        assert cleared.status_code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        config_path.unlink(missing_ok=True)
        if previous is None:
            dev_vars.unlink(missing_ok=True)
        else:
            dev_vars.write_text(previous, encoding="utf-8")
        monkeypatch.delenv("MOCK_APP_SECRET", raising=False)
