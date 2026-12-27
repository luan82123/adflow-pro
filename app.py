"""AdFlow Pro — Flask app. Route gốc giữ nguyên để template Jinja thả vào vẫn khớp.

Chạy mock: python app.py --mock
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import re
import secrets
import sys
import threading
import sqlite3
import time
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash as _flask_flash,
    g,
    has_request_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

import builder
import updater
import monitor as monitor_mod
from appconfig import (
    ConfigError,
    apply_config_mode,
    assert_safe_redirect,
    bind_runtime_config,
    broker_public_key_pem,
    broker_ready,
    account_url,
    broker_url,
    track_url,
    effective_mode,
    effective_oauth_mode,
    env,
    load_config,
    release_build,
    normalize_mode,
    resource_root,
    telegram_api_base,
)
from broker_client import (
    ACTIVATE_ERRORS,
    START_TIMEOUT,
    BrokerError,
    SELLER_CONTACT,
    account_login,
    account_refresh,
    broker_activate,
    broker_revoke,
    broker_start,
    new_exe_key,
    open_sealed,
    is_short_key,
    normalize_email,
    pkcs8_b64,
    signature_ok,
    split_sealed,
    v2_login,
    v2_refresh,
    v2_register,
)
from bulk import MUSIC_MAX_BYTES, JobManager, _seconds_until, _stamp_bodies, is_smart_plus_campaign
from license import b64u_encode, check_license, dev_public_key, embedded_public_key, locked_features
from redact import bind_secret_provider, redact
from security import (
    decrypt,
    encrypt,
    hash_password,
    load_or_create_token_key,
    new_totp_secret,
    otpauth_uri,
    qr_svg,
    totp_verify,
    verify_password,
)
from storage import Storage
from tiktok_api import TikTokAPI, TikTokError, file_upload_id, note_status_write

_login_hits: dict[str, list[float]] = {}
# V2: tài khoản chưa có gói / hết hạn / bị khoá chỉ vào được các trang này.
PENDING_OPEN = frozenset({"pending_page", "pending_check", "logout", "login", "static", "healthz", "support_report", "help_page"})

_AUTH_ERROR_TEXT = {
    "state": "Mã đăng nhập hoặc state không hợp lệ. Hãy thử lại.",
    "secret": "Chưa cấu hình App Secret. Hãy thử lại.",
    "tiktok": "TikTok không cấp token. Hãy thử lại.",
    "broker": "Không kết nối được qua AdFlow. Hãy thử lại.",
    "install": "Phiên không khớp máy này. Hãy thử lại.",
    "nokey": "Bản này chưa có khoá AdFlow. Hãy thử lại.",
    "signature": "Chữ ký không hợp lệ. Hãy thử lại.",
    "session": "Phiên kết nối đã dùng hoặc hết hạn. Hãy thử lại.",
    "decrypt": "Không giải được token. Hãy thử lại.",
    "empty": "TikTok không trả token. Hãy thử lại.",
    "redirect": "Redirect URI không được phép. Hãy thử lại.",
}
_AUTH_ERROR_DEFAULT = "Đăng nhập TikTok thất bại. Hãy thử lại từ AdFlow."


def _auth_error_message(code: str, rid: str) -> str:
    """Chỉ chuỗi cố định. Không ghép chữ tự do từ query."""
    if re.fullmatch(r"\d{1,8}", code or ""):
        text = f"TikTok từ chối mã {code}. Hãy thử lại."
    else:
        text = _AUTH_ERROR_TEXT.get(code or "", _AUTH_ERROR_DEFAULT)
    if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", rid or ""):
        text += f" request_id {rid}."
    return text


def telegram_config_warning() -> str:
    """Chỉ cảnh báo khi Telegram được bật (có ít nhất một biến) nhưng chưa đủ bộ ba."""
    names = ("ADFLOW_TELEGRAM_BOT_TOKEN", "ADFLOW_TELEGRAM_CHAT_ID", "ADFLOW_TELEGRAM_SECRET")
    present = [name for name in names if (env(name) or "").strip()]
    if not present:
        return ""
    missing = [name for name in names if name not in present]
    if not missing:
        return ""
    return "Telegram đang bật nhưng thiếu " + ", ".join(missing) + ". Cần đủ ADFLOW_TELEGRAM_BOT_TOKEN, ADFLOW_TELEGRAM_CHAT_ID và ADFLOW_TELEGRAM_SECRET."


def flash(message, category: str = "message") -> None:
    _flask_flash(redact(str(message or "")), category)


def report_telegram_failure(store, exc: BaseException) -> str:
    message = redact(f"Telegram không gửi được: {exc}")
    logging.getLogger("adflow").warning(message)
    try:
        store.set_setting("telegram_last_error", message[:500])
    except Exception:
        logging.getLogger("adflow").warning("Không lưu được lỗi Telegram.")
    return message
_scheduler_started = False
_mock_started = False


def _verify_license(token, public_key, *, mode: str, installation_id: str, require_installation_id: bool):
    """Sandbox và Live chỉ nhận khoá nhúng. Mock còn nhận giấy phép demo ký bằng khoá dev."""
    result = check_license(
        token,
        public_key,
        installation_id=installation_id,
        require_installation_id=require_installation_id,
        sold_binding=release_build(),
    )
    if mode == "mock" and result.reason == "Chữ ký giấy phép không hợp lệ.":
        dev = dev_public_key()
        if dev is not None and dev.public_bytes_raw() != public_key.public_bytes_raw():
            result = check_license(
                token,
                dev,
                installation_id=installation_id,
                require_installation_id=require_installation_id,
                sold_binding=release_build(),
            )
    return result


def create_app(config=None, *, start_scheduler: bool = False) -> Flask:
    config = config or load_config()
    resources = resource_root()
    app = Flask(
        __name__,
        template_folder=str(resources / "templates"),
        static_folder=str(resources / "static"),
    )
    from moneyfmt import money
    from rcflow import plainnum

    app.jinja_env.filters["money"] = money
    app.jinja_env.filters["plainnum"] = plainnum
    app.config.update(
        SECRET_KEY=config.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=config.cookie_secure,
        MAX_CONTENT_LENGTH=500 * 1024 * 1024,  # TikTok nhận video tới 500MB
        PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
    )
    token_key = load_or_create_token_key(config.data_dir / "token.key", config.token_key_b64)
    store = Storage(config.db_path, token_key)

    def _provider() -> tuple[str, ...]:
        found: list[str] = []

        def add(value: str) -> None:
            if value and len(value) >= 6 and value not in found:
                found.append(value)

        add(store.read_token() or "")
        add(store.read_token("sandbox") or "")
        add(getattr(config, "app_secret", "") or "")
        add(store.get_secret_setting("app_secret") or "")
        return tuple(found)

    bind_secret_provider(_provider)
    _install_output_filter()
    apply_effective_mode(config, store)
    bind_runtime_config(config)
    public_key = embedded_public_key()
    if not env("ADFLOW_SECRET_KEY"):
        config.secret_key = _protect_flask_secret(config.data_dir, token_key)
        app.config["SECRET_KEY"] = config.secret_key
    # Version 2: khách đăng ký/đăng nhập bằng email ngay trong app (máy chủ tài khoản V2), không còn mật khẩu quản trị
    # riêng trên máy và không nhập key. Bản đóng gói luôn bật; dev/test bật bằng ADFLOW_EMAIL_LOGIN=1.
    email_login = release_build() or env("ADFLOW_EMAIL_LOGIN", "") == "1"
    app.extensions.setdefault("adflow_flags", {})["email_login"] = email_login
    if email_login:
        if store.get_setting("must_set_admin_password") == "1":
            store.set_setting("must_set_admin_password", "0")
    else:
        _ensure_admin(store, config.mode)
    _apply_sandbox_env(store, config)
    if (
        not store.read_license_token()
        and config.demo_license_path.exists()
        and config.mode == "mock"
        and not release_build()
    ):
        store.save_license(config.demo_license_path.read_text(encoding="utf-8"))

    def api_client() -> TikTokAPI:
        """Token đúng slot của mode. Slot kia có token mà slot này không thì từ chối, không gửi request.

        Thiếu token hẳn (chưa kết nối) vẫn trả client rỗng để caller bắt lỗi trên lời gọi,
        giống trước khi tách slot. client() mới là chỗ từ chối sớm khi chưa kết nối.
        """
        mode = effective_mode()
        slot = "sandbox" if mode == "sandbox" else "live"
        token = store.read_token(slot)
        if mode in ("sandbox", "live"):
            owned = store.token_meta(slot).get("token_mode")
            other = store.token_meta("live" if slot == "sandbox" else "sandbox")
            if (not token or owned != slot) and other.get("connected"):
                raise TikTokError("Token không khớp chế độ đang chạy. Không gửi request.")
        return TikTokAPI(config.api_base, token, file_base=config.file_base, mode=mode)

    jobs = JobManager(store, api_client, start_sweeper=start_scheduler, mode_of=lambda: config.mode)
    store.fail_stale_read_jobs()
    app.extensions["adflow"] = {
        "config": config,
        "store": store,
        "jobs": jobs,
        "public_key": public_key,
        "updater": updater.Updater(Path(config.data_dir) / "updates"),
    }

    def license_state():
        token = store.read_license_token()
        installation = store.installation_id()
        # Kiểm chữ ký một lần mỗi request (trước đây 2-3 lần mỗi trang). Khoá theo token + máy
        # nên kích hoạt giấy phép mới giữa request vẫn được kiểm lại.
        key = (token, installation, config.mode)
        cached = g.get("_license_cache") if has_request_context() else None
        if cached and cached[0] == key:
            return cached[1]
        result = _verify_license(
            token,
            public_key,
            mode=config.mode,
            installation_id=installation,
            require_installation_id=config.mode != "mock",
        )
        if has_request_context():
            g._license_cache = (key, result)
        return result

    def current_user():
        user_id = session.get("user_id")
        if user_id:
            user = store.get_user_by_id(int(user_id))
            epoch = int((user or {}).get("session_epoch") or 0)
            if user and int(session.get("auth_epoch") or 0) == epoch:
                return user
            session.pop("user_id", None)
            session.pop("auth_epoch", None)
        if config.mode == "mock" and config.open_mock:
            return store.get_user(env("ADFLOW_ADMIN_EMAIL", "admin@adflow.local"))
        return None

    def feature_required(feature: str):
        def deco(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                lic = license_state()
                if not lic.allows(feature):
                    if request.path.startswith("/api/"):
                        return jsonify({"ok": False, "error": "Gói hiện tại không có tính năng này."}), 403
                    flash("Gói hiện tại không có tính năng này. Mở trang Giấy phép để nâng cấp.")
                    return redirect(url_for("license_page"))
                return fn(*args, **kwargs)

            return wrapper

        return deco

    def admin_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = getattr(g, "user", None)
            if not user or user.get("role") != "admin":
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    @app.before_request
    def redirect_ipv4_loopback():
        """Cookie phiên gắn host. Chỉ chuyển giữa các host loopback khi khác public_base."""
        if request.method != "GET":
            return None
        if request.path == "/callback" or request.path.startswith("/callback/"):
            return None
        if request.path == "/healthz":
            return None
        from urllib.parse import urlsplit

        request_host = (urlsplit("//" + (request.host or "")).hostname or "").lower()
        base = urlsplit(config.public_base or "")
        base_host = (base.hostname or "").lower()
        loopback = {"127.0.0.1", "localhost", "::1"}
        if request_host not in loopback or base_host not in loopback or request_host == base_host:
            return None
        if not base.netloc:
            return None
        from urllib.parse import parse_qsl, urlencode

        kept = [
            (key, value)
            for key, value in parse_qsl(request.query_string.decode("utf-8", "replace"), keep_blank_values=True)
            if key.lower() not in {"code", "state"}
        ]
        query = ("?" + urlencode(kept)) if kept else ""
        return redirect(f"{base.scheme or 'http'}://{base.netloc}{request.path}{query}", code=302)

    @app.before_request
    def prepare():
        if request.endpoint in ("static", "healthz"):
            return None
        session.permanent = True
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        if request.method == "POST" and request.endpoint != "telegram_webhook":
            payload = request.get_json(silent=True) or {}
            sent = str(request.form.get("csrf") or request.headers.get("X-CSRF-Token") or payload.get("csrf") or "")
            expected = str(session.get("csrf") or "")
            if len(sent) != len(expected) or not hmac.compare_digest(sent, expected):
                abort(400)
        had_session_user = bool(session.get("user_id"))
        user = current_user()
        if had_session_user and user and "logged_in" not in session and not (config.mode == "mock" and config.open_mock):
            session["logged_in"] = True
        if email_login and user is None and request.endpoint not in ("static", "healthz", "login"):
            user = _auto_login()
        g.user = user
        g.license = license_state()
        g.config = config
        g.store = store
        open_endpoints = {"login", "healthz", "static", "telegram_webhook", "callback", "auth_error", "broker_finish"}
        if email_login and user is not None and store.get_setting("account_status") != "active":
            if request.endpoint not in PENDING_OPEN:
                return redirect(url_for("pending_page"))
        if store.get_setting("must_set_admin_password") == "1":
            open_endpoints |= {"onboarding", "onboarding_admin", "onboarding_skip"}
            posting_login = request.endpoint == "login" and request.method == "POST"
            if not posting_login and request.endpoint not in {"onboarding", "onboarding_admin", "onboarding_skip", "static", "healthz"}:
                return redirect(url_for("onboarding", step="admin"))
        if config.mode != "mock" or not config.open_mock:
            if request.endpoint not in open_endpoints and user is None:
                return redirect(url_for("login", next=request.path if request.path.startswith("/") else "/accounts"))
        elif user and "user_id" not in session and request.endpoint not in ("static",):
            session["user_id"] = user["id"]
            session["auth_epoch"] = int(user.get("session_epoch") or 0)
        return None

    @app.before_request
    def _timing_start():
        g._t0 = time.monotonic()

    @app.after_request
    def _timing_log(response):
        started = getattr(g, "_t0", None)
        if started is not None:
            took = time.monotonic() - started
            if took > 2.0:
                logging.getLogger("adflow.slow").warning("Trang chậm: %s %s mất %.1fs", request.method, request.path, took)
        return response

    @app.after_request
    def headers(response):
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        kind = (response.mimetype or "")
        if kind.startswith(("video/", "image/")) and request.path.startswith(("/creatives", "/media", "/uploads")):
            response.headers["Content-Disposition"] = "attachment"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        )
        return response

    @app.context_processor
    def inject():
        lic = getattr(g, "license", None)
        site = account_url() if email_login else broker_url()
        plan_exp = int(store.get_setting("account_plan_exp") or 0)
        adflow_account = {
            "email": store.get_setting("account_email") or "",
            "tier": store.get_setting("account_tier") or "",
            "plan_exp": time.strftime("%d/%m/%Y", time.localtime(plan_exp)) if plan_exp else "",
            "error": store.get_setting("account_error") or "",
            "signup_url": f"{site.rstrip('/')}/dang-ky" if site else "",
            "account_url": f"{site.rstrip('/')}/tai-khoan" if site else "",
        }
        import imagefit

        current_version = __import__("version").APP_VERSION
        latest = store.get_setting("update_version") or ""
        app_update = None
        # Chỉ nhắc khi bản trên máy chủ MỚI HƠN (không bao giờ «cập nhật» về bản số nhỏ hơn).
        if updater.is_newer(latest, current_version):
            app_update = {"version": latest, "url": store.get_setting("update_url") or "", "notes": store.get_setting("update_notes") or "",
                          "auto": updater.can_self_update() and bool(store.get_setting("update_sha256")),
                          "state": app.extensions["adflow"]["updater"].snapshot()}
        sync_state = app.extensions["adflow"].get("catalog_sync_state")
        return {
            "catalog_sync": (sync_state() if sync_state and request.endpoint == "index" else {}),
            "app_update": app_update,
            "email_login": email_login,
            "image_accept": imagefit.IMAGE_ACCEPT,
            "adflow_account": adflow_account,
            "csrf": session.get("csrf", ""),
            "mode": config.mode,
            "app_mode": {"mock": "MOCK", "sandbox": "Sandbox", "live": "Live"}.get(config.mode, "MOCK"),
            "license": lic,
            "current_user": getattr(g, "user", None),
            "nav": _nav(lic),
            "tracking_on": bool(track_url()),
            "connected": store.token_meta("sandbox" if config.mode == "sandbox" else "live").get("connected", False),
            "business_centers": store.list_bcs(),
            "B": _labels(),
            "has_endpoint": lambda name: name in app.view_functions,
            "locked_features": locked_features(lic),
            "telegram_warning": telegram_config_warning(),
            "telegram_last_error": store.get_setting("telegram_last_error", ""),
            "logged_in": bool(session.get("logged_in")),
            "redirect_uri": config.redirect_uri,
            "app_id": config.app_id or store.get_setting("app_id") or "",
            "app_version": __import__("version").APP_VERSION,
            "support_contact": __import__("appconfig").SUPPORT_CONTACT,
            "oauth_mode": "broker" if effective_oauth_mode(store.get_setting("oauth_mode", "")) == "broker" else "byo",
            "live_write_enabled": __import__("guard").live_write_enabled(store),
            "onboarding_pending": __import__("rcflow").onboarding_pending(store),
            "sandbox_offered": not release_build(),
            "sandbox_retired_notice": store.get_setting("sandbox_retired_notice") == "1",
        }

    def render(name: str, **kwargs):
        return render_template(name, **kwargs)

    def client() -> TikTokAPI:
        api = api_client()
        if not api.access_token:
            raise TikTokError("Chưa kết nối TikTok.")
        return api

    def app_credentials() -> tuple[str, str]:
        app_id = config.app_id or store.get_setting("app_id")
        secret = config.app_secret or store.get_secret_setting("app_secret")
        if config.mode == "mock" and not app_id:
            app_id, secret = "mock-app", secret or "mock-secret"
        return app_id, secret

    def _sandbox_notice() -> str:
        return "không hỗ trợ trên Sandbox" if config.mode == "sandbox" else ""

    def sync_from_tiktok() -> list[str]:
        api = client()
        if config.mode == "sandbox":
            _sync_sandbox_accounts(api)
            return []
        warnings = sync_catalog(api, store)
        note = f"{len(store.list_accounts())} tài khoản"
        if warnings:
            note += ". " + " ".join(warnings)
        store.audit("sync", note, _actor(), request.remote_addr or "")
        return warnings

    def _sync_sandbox_accounts(api: TikTokAPI) -> None:
        """Sandbox không có Business Center. Đồng bộ đúng các advertiser id đã dán."""
        ids = [str(item) for item in (store.token_meta("sandbox").get("advertiser_ids") or []) if str(item).strip()]
        store.replace_bcs([])
        accounts = [
            {
                "advertiser_id": adv,
                "bc_id": "",
                "name": adv,
                "status": "",
                "currency": "VND",
                "balance": 0,
            }
            for adv in ids
        ]
        sync_error = ""
        if accounts:
            try:
                info = api.advertiser_info([row["advertiser_id"] for row in accounts])
                by_id = {str(row.get("advertiser_id")): row for row in info.get("list") or []}
            except TikTokError as exc:
                by_id = {}
                sync_error = redact(str(exc))
            for row in accounts:
                extra = by_id.get(row["advertiser_id"]) or {}
                row["name"] = extra.get("name") or extra.get("advertiser_name") or row["name"]
                row["status"] = extra.get("status") or row["status"]
                row["currency"] = extra.get("currency") or row["currency"]
                row["balance"] = extra.get("balance") if extra.get("balance") is not None else row["balance"]
        store.replace_accounts(accounts)
        pixels = []
        identities = []
        for account in accounts:
            try:
                pixel_data = api.pixel_list(account["advertiser_id"])
                for pixel in pixel_data.get("pixels") or pixel_data.get("list") or []:
                    pixel["bc_id"] = ""
                    pixel["advertiser_id"] = account["advertiser_id"]
                    pixels.append(pixel)
            except TikTokError as exc:
                sync_error = sync_error or redact(str(exc))
            try:
                ident = api.identity_get(account["advertiser_id"])
                for row in ident.get("identity_list") or []:
                    identities.append(_stamp_identity(row, account["advertiser_id"]))
            except TikTokError as exc:
                sync_error = sync_error or redact(str(exc))
        store.replace_pixels(pixels)
        store.replace_identities(identities)
        if sync_error:
            store.audit("sync_failed", f"sandbox {sync_error}", _actor(), request.remote_addr or "")
            raise TikTokError(sync_error)
        store.audit("sync", f"sandbox {len(accounts)} tài khoản", _actor(), request.remote_addr or "")

    def _actor() -> str:
        user = getattr(g, "user", None)
        return user["email"] if user else ""

    def _remember_draft(spec: dict, name: str) -> str:
        draft_id = secrets.token_hex(16)
        session["wizard_draft_id"] = draft_id
        session.pop("wizard_spec", None)
        store.save_wizard_draft(draft_id, spec, name, _actor())
        return draft_id

    def _load_draft() -> dict | None:
        draft_id = session.get("wizard_draft_id") or ""
        if not draft_id:
            return None
        draft = store.get_wizard_draft(draft_id)
        if not draft or not isinstance(draft.get("spec"), dict):
            return None
        return draft["spec"]

    def _telegram_note(text: str) -> None:
        try:
            result = monitor_mod.send_telegram_message(
                env("ADFLOW_TELEGRAM_BOT_TOKEN", ""),
                env("ADFLOW_TELEGRAM_CHAT_ID", ""),
                text,
                api_base=telegram_api_base(),
            )
            if not result.get("skipped"):
                store.set_setting("telegram_last_error", "")
        except Exception as exc:
            message = report_telegram_failure(store, exc)
            if has_request_context():
                flash(message)

    def guard_account_count(count: int):
        lic = license_state()
        if not lic.valid:
            return "Chưa có giấy phép hợp lệ."
        if lic.max_ad_accounts and count > lic.max_ad_accounts:
            return f"Gói {lic.tier} chỉ được thao tác tối đa {lic.max_ad_accounts} tài khoản quảng cáo."
        return ""

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True, "mode": config.mode})

    # ---------- Version 2: tài khoản email trong app ----------

    def _device_label() -> str:
        import socket as _socket

        kind = "Mac" if sys.platform == "darwin" else "Windows" if sys.platform == "win32" else "Máy tính"
        return f"{kind} · {_socket.gethostname()[:40]}"

    def _local_user_for(email: str) -> dict:
        user = store.get_user(email)
        if not user:
            # Người dùng cục bộ chỉ để gắn phiên; đăng nhập luôn qua máy chủ tài khoản nên mật khẩu này không ai dùng.
            store.upsert_user(email, hash_password(secrets.token_urlsafe(24)), "admin")
            user = store.get_user(email)
        return user

    def _sign_in(user: dict) -> None:
        session["user_id"] = user["id"]
        session["auth_epoch"] = int(user.get("session_epoch") or 0)
        session["logged_in"] = True

    def _auto_login():
        """Máy đã đăng nhập tài khoản (còn refresh) thì mở app là vào luôn, tới khi bấm Đăng xuất."""
        email = store.get_setting("account_email") or ""
        if not email or not store.get_secret_setting("account_refresh"):
            return None
        user = store.get_user(email)
        if not user:
            return None
        _sign_in(user)
        return user

    def _apply_v2(result: dict) -> str:
        """Lưu trạng thái tài khoản V2. Có gói thì lưu license. Trả '' hoặc câu lỗi."""
        if result.get("refresh"):
            store.set_secret_setting("account_refresh", str(result["refresh"]))
        status = str(result.get("status") or "")
        for key, value in (
            ("account_email", str(result.get("email") or "")),
            ("account_name", str(result.get("name") or "")),
            ("account_tier", str(result.get("tier") or "")),
            ("account_plan_exp", str(int(result.get("plan_exp") or 0))),
            ("account_contact", str(result.get("contact") or "")[:200]),
            ("account_last_refresh", str(int(time.time()))),
            ("account_error", ""),
        ):
            store.set_setting(key, value)
        if status == "active":
            checked = _verify_license(
                str(result.get("license") or ""), public_key, mode=config.mode, installation_id=store.installation_id(),
                require_installation_id=config.mode != "mock",
            )
            if not checked.valid:
                store.set_setting("account_status", "error")
                store.set_setting("account_error", checked.reason)
                return checked.reason
            store.save_license(str(result["license"]))
        store.set_setting("account_status", status)
        return ""

    def _forget_account() -> None:
        store.set_secret_setting("account_refresh", "")
        for key in ("account_email", "account_name", "account_tier", "account_plan_exp", "account_status", "account_error", "account_contact"):
            store.set_setting(key, "")

    def _v2_refresh_once(force: bool = False) -> str:
        refresh = store.get_secret_setting("account_refresh") if store.get_setting("account_email") else ""
        if not refresh:
            return ""
        last = int(store.get_setting("account_last_refresh") or 0)
        lic_exp = int(getattr(license_state(), "exp", 0) or 0)
        active = store.get_setting("account_status") == "active"
        due = force or not active or time.time() - last > 20 * 3600 or (lic_exp and lic_exp - time.time() < 3 * 86400)
        if not due:
            return ""
        try:
            result = v2_refresh(account_url(), store.installation_id(), refresh, timeout=START_TIMEOUT)
        except BrokerError as exc:
            if exc.code == "device_removed":
                # Người bán gỡ máy / khách đổi máy: phải đăng nhập lại.
                _forget_account()
                return str(exc)
            store.set_setting("account_error", str(exc))
            return str(exc)
        return _apply_v2(result)

    def _email_auth():
        tab = "register" if (request.values.get("tab") or request.form.get("action")) == "register" else "login"
        nxt = request.values.get("next") or "/accounts"
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/accounts"
        if request.method == "GET":
            if g.user:
                return redirect(nxt)
            return render("login_email.html", tab=tab, next=nxt, values={})
        ip = request.remote_addr or "?"
        now = time.time()
        hits = [item for item in _login_hits.get(ip, []) if now - item < 300]
        if len(hits) >= 12:
            abort(429)
        values = {
            "email": (request.form.get("email") or "").strip()[:254],
            "name": (request.form.get("name") or "").strip()[:100],
            "phone": (request.form.get("phone") or "").strip()[:30],
        }
        password = request.form.get("password") or ""
        try:
            if tab == "register":
                result = v2_register(
                    account_url(), values["email"], password, request.form.get("again") or "", values["name"], values["phone"],
                    store.installation_id(), _device_label(),
                )
            else:
                result = v2_login(account_url(), values["email"], password, store.installation_id(), _device_label())
        except BrokerError as exc:
            hits.append(now)
            _login_hits[ip] = hits
            flash(str(exc))
            return render("login_email.html", tab=tab, next=nxt, values=values), 400
        problem = _apply_v2(result)
        user = _local_user_for(str(result.get("email") or normalize_email(values["email"])))
        _sign_in(user)
        session["csrf"] = secrets.token_hex(16)
        store.audit("account_login", f"{tab} {result.get('status')}", user["email"], ip)
        # Bước «quản trị» và «license» của hướng dẫn đầu tiên đã xong nhờ tài khoản.
        state = __import__("rcflow").onboarding_state(store)
        for step in ("welcome", "admin", "license"):
            if step not in state["done"]:
                state["done"] = list(state["done"]) + [step]
        __import__("rcflow").save_onboarding_state(store, state)
        if problem:
            flash(problem)
        if store.get_setting("account_status") != "active":
            return redirect(url_for("pending_page"))
        flash(f"Chào {user['email']} · gói {str(result.get('tier') or '').capitalize()}.")
        return redirect(nxt)

    @app.get("/cho-kich-hoat")
    def pending_page():
        if not g.user:
            return redirect(url_for("login"))
        status = store.get_setting("account_status") or ""
        if status == "active":
            return redirect(url_for("index"))
        return render(
            "pending.html",
            status=status,
            email=store.get_setting("account_email") or g.user.get("email"),
            contact=store.get_setting("account_contact") or SELLER_CONTACT,
            error=store.get_setting("account_error") or "",
        )

    _pending_checked = {"at": 0.0}

    @app.post("/cho-kich-hoat/kiem-tra")
    def pending_check():
        if not g.user:
            return jsonify({"ok": False, "status": "signed_out"}), 401
        if time.time() - _pending_checked["at"] >= 15:
            _pending_checked["at"] = time.time()
            account_refresh_once(force=True)
        status = store.get_setting("account_status") or ""
        if not store.get_setting("account_email"):
            status = "signed_out"
        return jsonify({"ok": True, "status": status, "error": store.get_setting("account_error") or ""})

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if email_login:
            return _email_auth()
        if request.method == "POST":
            ip = request.remote_addr or "?"
            now = time.time()
            hits = [item for item in _login_hits.get(ip, []) if now - item < 300]
            if len(hits) >= 8:
                abort(429)
            _login_hits[ip] = hits
            email = (request.form.get("email") or "").strip().lower()
            password = request.form.get("password") or ""
            def _fail_login():
                hits.append(now)
                _login_hits[ip] = hits

            if config.mode != "mock" and password == "Adflow@123":
                _fail_login()
                flash(
                    "Mật khẩu mặc định không dùng được ngoài chế độ mock. "
                    "Chạy AdFlowPro.exe --reset-admin-password. "
                    "Xem mục Đặt lại mật khẩu quản trị trong Hướng dẫn sử dụng."
                )
                return render("login.html"), 401
            user = store.get_user(email)
            if not user or not verify_password(password, user["password_hash"]):
                _fail_login()
                flash("Sai email hoặc mật khẩu.")
                return render("login.html"), 401
            if user.get("totp_secret"):
                code = (request.form.get("code") or "").strip()
                if not code:
                    flash("Nhập mã 2FA.")
                    return render("login.html", need_2fa=True, email=email), 401
                if not totp_verify(user["totp_secret"], code):
                    _fail_login()
                    flash("Mã 2FA không đúng.")
                    return render("login.html", need_2fa=True, email=email), 401
            session["user_id"] = user["id"]
            session["auth_epoch"] = int(user.get("session_epoch") or 0)
            session["logged_in"] = True
            session["csrf"] = secrets.token_hex(16)
            nxt = request.form.get("next") or "/accounts"
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = "/accounts"
            return redirect(nxt)
        if "label" in request.args and current_user():
            return auth_start()
        return render("login.html", next=request.args.get("next") or "/accounts")

    @app.post("/logout")
    def logout():
        if email_login:
            _forget_account()
        user = getattr(g, "user", None)
        if user:
            store.bump_session_epoch(user["email"])
            store.audit("logout", "thu hồi phiên", user["email"], request.remote_addr or "")
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def home():
        return redirect(url_for("index"))

    @app.get("/accounts")
    @feature_required("accounts")
    def index():
        rows = store.list_accounts()
        query = (request.args.get("q") or "").strip().lower()
        status = request.args.get("status") or ""
        if query:
            rows = [row for row in rows if query in row["name"].lower() or query in row["advertiser_id"]]
        if status:
            rows = [row for row in rows if row["status"] == status]
        bcs = store.list_bcs()
        counts: dict[str, int] = {}
        advertisers = []
        for row in rows:
            membership = _memberships(row)
            for bc_id in membership:
                counts[bc_id] = counts.get(bc_id, 0) + 1
            advertisers.append(
                {
                    "advertiser_id": row["advertiser_id"],
                    "name": row.get("name") or "",
                    "status": row.get("status") or "",
                    "currency": row.get("currency") or "?",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "balance": row.get("balance"),
                    "company": "",
                    "role": "",
                    "bc_id_list": membership,
                    "bc_names": row.get("bc_name") or "",
                    "connections": ["TikTok"] if store.token_meta("sandbox" if config.mode == "sandbox" else "live").get("connected") else [],
                    "authorized": False,
                }
            )
        for bc in bcs:
            bc["advertiser_count"] = counts.get(bc["bc_id"], 0)
        meta = store.token_meta("sandbox" if config.mode == "sandbox" else "live")
        connections = []
        if meta.get("connected"):
            connections.append(
                {
                    "id": 1,
                    "label": "Kết nối TikTok",
                    "bc_count": len(bcs),
                    "adv_count": len(advertisers),
                    "created_at": meta.get("obtained_at") or "",
                    "last_sync_at": meta.get("obtained_at") or "",
                    "last_error": None,
                }
            )
        ready = bool(app_credentials()[0]) or (effective_oauth_mode(store.get_setting("oauth_mode", "")) == "broker" and broker_ready())
        templates = []
        for item in store.list_templates():
            templates.append({**item, "data": item.get("spec") or {}, "updated_at": item.get("updated_at") or item.get("created_at") or ""})
        return render(
            "index.html",
            connections=connections,
            advertisers=advertisers,
            bcs=bcs,
            config_ready=ready or config.mode == "mock",
            templates=templates,
        )

    @app.post("/sync")
    @feature_required("accounts")
    def sync():
        try:
            warnings = sync_from_tiktok() or []
            message = "Đã đồng bộ Business Center và tài khoản quảng cáo."
            if warnings:
                secret = store.read_token("sandbox" if config.mode == "sandbox" else "live")
                app_secret = config.app_secret or store.get_secret_setting("app_secret")
                message += " " + _redact_secrets(" ".join(warnings), secret, app_secret)
            flash(message)
        except Exception as exc:
            secret = store.read_token("sandbox" if config.mode == "sandbox" else "live")
            app_secret = config.app_secret or store.get_secret_setting("app_secret")
            detail = _safe_detail(exc, secret, app_secret)
            _log.error("sync failed: %s", detail)
            flash(f"Đồng bộ thất bại: {detail or 'lỗi không xác định'}")
        return redirect(url_for("index"))

    @app.post("/accounts/sync")
    @feature_required("accounts")
    def accounts_sync():
        return sync()

    @app.post("/accounts/select")
    @feature_required("accounts")
    def accounts_select():
        ids = request.form.getlist("advertiser_ids")
        message = guard_account_count(len(ids))
        if message:
            flash(message)
            return redirect(url_for("index"))
        session["selected"] = ids
        store.audit("select_accounts", ",".join(ids), _actor(), request.remote_addr or "")
        return redirect(url_for("template_edit"))

    def _template_to_spec(template):
        return builder.template_to_spec(template)

    def _present_media(template):
        rows = store.list_media()
        by_id = {str(row["id"]): row for row in rows}
        by_video = {str(row["video_id"]): row for row in rows if row.get("video_id")}
        videos = [str(item) for item in (getattr(template, "videos", None) or []) if str(item).strip()]
        raw_video = str(getattr(template, "video_id", "") or "")
        if raw_video and raw_video not in videos:
            match = by_video.get(raw_video)
            token = str(match["id"]) if match else raw_video
            if token not in videos:
                videos.insert(0, token)
        template.videos = videos
        media = {}
        for key, row in by_id.items():
            media[key] = {
                "id": row["id"],
                "filename": row["filename"],
                "size": int(row["size"] or 0),
                "video_id": row.get("video_id") or "",
                "owner_email": row.get("owner_email") or "",
            }
        for key in videos:
            if key not in media:
                media[key] = {"filename": key, "size": 0, "video_id": key}
        library = [
            {
                "id": row["id"],
                "filename": row["filename"],
                "video_id": row.get("video_id") or "",
                "size": int(row["size"] or 0),
                "owner_email": row.get("owner_email") or "",
            }
            for row in rows
            if (row.get("kind") or "video") == "video" and row.get("video_id")
        ]
        return media, library

    def _write_video_blob(safe_name: str, blob: bytes) -> tuple[str, str]:
        digest = hashlib.sha256(blob).hexdigest()
        owner = (getattr(g, "user", None) or {}).get("email") or ""
        existing = store.find_media_by_hash(digest, owner)
        if existing:
            return str(existing["id"]), str(existing.get("video_id") or "")
        folder = config.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{secrets.token_hex(6)}-{safe_name}"
        path.write_bytes(blob)
        accounts = store.list_accounts()
        selected = [item for item in (session.get("selected") or []) if item]
        advertiser_id = selected[0] if selected else (accounts[0]["advertiser_id"] if accounts else "")
        video_id = ""
        try:
            if advertiser_id and store.read_token("sandbox" if config.mode == "sandbox" else "live"):
                data = client().upload_video(advertiser_id, str(path))
                video_id = file_upload_id(data, "video_id")
        except Exception:
            path.unlink(missing_ok=True)
            raise
        media_id = store.add_media(safe_name, len(blob), str(path), video_id, "video", owner, digest)
        if video_id and advertiser_id:
            store.save_media_video(int(media_id), advertiser_id, video_id)
        return str(media_id), video_id

    def _read_new_videos() -> tuple[list[tuple[str, bytes]], list[str]]:
        blobs: list[tuple[str, bytes]] = []
        errors: list[str] = []
        for upload in request.files.getlist("new_videos"):
            if not upload or not upload.filename:
                continue
            safe_name = _safe_filename(upload.filename)
            blob = upload.read()
            if not safe_name.lower().endswith((".mp4", ".mov")) or not _magic_ok(safe_name, blob):
                errors.append(f"{safe_name or 'video'} không phải mp4/mov hợp lệ.")
                continue
            blobs.append((safe_name, blob))
        return blobs, errors

    def _write_image_blob(safe_name: str, blob: bytes) -> tuple[str, str]:
        digest = hashlib.sha256(blob).hexdigest()
        owner = (getattr(g, "user", None) or {}).get("email") or ""
        existing = store.find_media_by_hash(digest, owner)
        if existing:
            return str(existing["id"]), str(existing.get("video_id") or "")
        folder = config.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{secrets.token_hex(6)}-{safe_name}"
        path.write_bytes(blob)
        accounts = store.list_accounts()
        selected = [item for item in (session.get("selected") or []) if item]
        advertiser_id = selected[0] if selected else (accounts[0]["advertiser_id"] if accounts else "")
        image_id = ""
        try:
            if advertiser_id and store.read_token("sandbox" if config.mode == "sandbox" else "live"):
                data = client().upload_image(advertiser_id, str(path))
                image_id = file_upload_id(data, "image_id")
        except TikTokError:
            image_id = ""
        media_id = store.add_media(safe_name, len(blob), str(path), image_id, "image", owner, digest)
        return str(media_id), image_id

    def _apply_posted_cover(template) -> str | None:
        if request.form.get("remove_cover") == "1":
            template.cover_media = None
            return None
        upload = request.files.get("new_cover")
        if not upload or not upload.filename:
            return None
        safe_name, blob, problem = _normalize_image(_safe_filename(upload.filename), upload.read())
        if problem:
            return problem
        media_id, _image_id = _write_image_blob(safe_name, blob)
        template.cover_media = int(media_id) if str(media_id).isdigit() else media_id
        return None

    def _apply_posted_videos(template, blobs: list[tuple[str, bytes]] | None = None) -> list[str]:
        errors: list[str] = []
        rows = store.list_media()
        by_id = {str(row["id"]): row for row in rows}
        by_video = {str(row["video_id"]): row for row in rows if row.get("video_id")}
        chosen: list[str] = []
        seen: set[str] = set()

        def add(key: str) -> None:
            key = str(key or "").strip()
            if not key or key in seen:
                return
            seen.add(key)
            chosen.append(key)

        posted_file = bool(blobs)
        for safe_name, blob in blobs or []:
            try:
                media_id, video_id = _write_video_blob(safe_name, blob)
            except (ValueError, TikTokError) as exc:
                errors.append(redact(str(exc)))
                continue
            row = {"id": media_id, "video_id": video_id}
            by_id[media_id] = row
            if video_id:
                by_video[video_id] = row
            add(media_id)
        # A newly chosen video replaces the active (first) video. Retain the
        # checked older videos afterwards so they remain available in the form.
        add(request.form.get("library_video") or "")
        for key in request.form.getlist("keep_videos"):
            add(key)
        if not chosen and not posted_file:
            return errors
        normalized: list[str] = []
        video_id = ""
        for key in chosen:
            row = by_id.get(key) or by_video.get(key)
            token = str(row["id"]) if row else key
            if token in normalized:
                continue
            if not normalized:
                video_id = str(row.get("video_id") or "") if row else key
            normalized.append(token)
        template.videos = normalized
        template.video_id = video_id
        return errors

    def _apply_carousel_uploads(current) -> list[str]:
        """QL-28 B: ảnh carousel mới tải lên → thư viện (kind=image) → thêm vào carousel_media."""
        files = [item for item in request.files.getlist("new_carousel_images") if item and item.filename]
        if not files:
            return []
        errors = []
        chosen = list(getattr(current, "carousel_media", None) or [])
        for upload in files:
            safe_name, blob, problem = _normalize_image(_safe_filename(upload.filename), upload.read())
            if problem:
                errors.append(problem)
                continue
            media_id, _ = _write_image_blob(safe_name, blob)
            if str(media_id) not in chosen:
                chosen.append(str(media_id))
        if len(chosen) > 35:
            errors.append("Quảng cáo carousel tối đa 35 ảnh.")
            chosen = chosen[:35]
        current.carousel_media = chosen
        return errors

    def _apply_music_upload(current) -> list[str]:
        """V2: «Nhạc của tôi» cho quảng cáo ảnh (carousel). File MP3 ≤10MB lưu trong thư viện (kind=music);
        lúc tạo, app tải file lên từng TK (bulk.upload_carousel_music)."""
        upload = request.files.get("new_music")
        if not upload or not upload.filename:
            if str(getattr(current, "music_id", "") or "") == builder.MUSIC_UPLOAD and not str(getattr(current, "music_media", "") or ""):
                return ["Đã chọn «Nhạc của tôi»: hãy chọn file nhạc MP3 trên máy."]
            return []
        safe_name = _safe_filename(upload.filename)
        blob = upload.read(MUSIC_MAX_BYTES + 1)
        if not safe_name.lower().endswith(".mp3"):
            return [f"Nhạc {safe_name}: TikTok chỉ nhận file MP3 cho quảng cáo ảnh."]
        if len(blob) > MUSIC_MAX_BYTES:
            return [f"Nhạc {safe_name} lớn hơn 10MB (giới hạn của TikTok cho quảng cáo ảnh)."]
        if not (blob[:3] == b"ID3" or (len(blob) > 1 and blob[0] == 0xFF and (blob[1] & 0xE0) == 0xE0)):
            return [f"Nhạc {safe_name} không phải file MP3 hợp lệ. Hãy xuất lại sang MP3."]
        digest = hashlib.sha256(blob).hexdigest()
        owner = (getattr(g, "user", None) or {}).get("email") or ""
        existing = store.find_media_by_hash(digest, owner)
        if existing and existing.get("kind") == "music":
            media_id = int(existing["id"])
        else:
            folder = config.data_dir / "uploads"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{secrets.token_hex(6)}-{safe_name}"
            path.write_bytes(blob)
            media_id = store.add_media(safe_name, len(blob), str(path), "", "music", owner, digest)
        current.music_media = str(media_id)
        current.music_id = builder.MUSIC_UPLOAD
        return []

    def _apply_budget_input_mode(current, stored_spec: dict, form) -> list[str]:
        """QL-30. Server tự quy đổi; số trên form (client) không được tin.

        - «Theo từng tiền tệ» (mặc định): giữ số nhập tay, bỏ budget_source.
        - «Theo USD»: quy đổi bằng tỷ giá hiện tại và ghi cứng số theo tiền tệ vào mẫu.
          Nếu mẫu đã lưu cùng số USD với bản tỷ giá cũ và người dùng KHÔNG bấm «Quy đổi lại»,
          giữ nguyên số đã lưu (tỷ giá đổi không làm đổi tiền âm thầm).
        """
        import fx

        mode = "usd" if form.get("budget_input_mode") == "usd" else "currency"
        if mode == "currency":
            current.budget_input_mode = "currency"
            if hasattr(current, "budget_source"):
                current.budget_source = None
            return []
        posted = fx.parse_decimal(form.get("budget_usd"))
        old_source = (stored_spec or {}).get("budget_source") if isinstance(stored_spec, dict) else None
        reconvert = form.get("budget_reconvert") == "1"
        if (
            isinstance(old_source, dict)
            and posted is not None
            and fx.parse_decimal(old_source.get("usd")) == fx.round_for(posted, "USD")
            and not reconvert
            and isinstance(stored_spec.get("budgets"), dict)
        ):
            current.budgets = dict(stored_spec["budgets"])
            current.budget_input_mode = "usd"
            current.budget_source = dict(old_source)
            return []
        data = {"budgets": dict(current.budgets or {})}
        errors = fx.apply_usd_budget(data, store, form.get("budget_usd"))
        if errors:
            return errors
        current.budgets = data["budgets"]
        current.budget_input_mode = "usd"
        current.budget_source = data["budget_source"]
        return []

    def _template_context(template, errors=None, name="", tid=None):
        selected = session.get("selected") or []
        chosen = [row for row in store.list_accounts() if not selected or row["advertiser_id"] in selected]
        pixels = builder.PixelList(store.list_pixels())
        by_account = {}
        for account in chosen:
            owned = builder.pixels_for_account(pixels, account["advertiser_id"])
            by_account[account["advertiser_id"]] = [
                {"pixel_id": item["pixel_id"], "name": item.get("name") or item.get("pixel_name"), "events": [builder.event_code(ev) for ev in item.get("events") or []]}
                for item in owned
            ]
        if getattr(template, "mode", None) == "manual":
            template.mode = "legacy"
        media, library = _present_media(template)
        owner = str(((getattr(g, "user", None) or {}).get("email")) or "").strip().lower()
        image_library = [
            {"id": row["id"], "filename": row.get("filename") or f"#{row['id']}"}
            for row in store.list_media("image")
            if str(row.get("owner_email") or "") in ("", owner)
        ]
        import fx

        fx_row = fx.load_rates(store)
        fx_ok, fx_note = fx.usable(fx_row)
        tracking_links = []
        if track_url():
            import tracking

            tracking_links = tracking.cached_links(store)
        return dict(
            tracking_links=tracking_links,
            image_library=image_library,
            fx_rates_js={cur: str(fx_row["rates"][cur]) for cur in fx.TARGETS} if fx_row and fx_ok else {},
            fx_note=fx_note,
            fx_ok=fx_ok,
            fx_version=fx_row["version"] if fx_row else 0,
            fx_updated_vn=_vn_clock(fx_row["created_at"]) if fx_row else "",
            fx_drift=fx.template_rate_drift(template.as_dict() if hasattr(template, "as_dict") else {}, store),
            t=template,
            name=name,
            tid=tid,
            errors=errors or [],
            media=media,
            library=library,
            objectives=builder.objectives_for_ui(),
            accounts=[{"id": row["advertiser_id"], "name": row["name"]} for row in chosen],
            accounts_scope="selected" if selected else "connected",
            pixels_by_account=by_account,
            bc_pixels=[
                {
                    "pixel_id": item["pixel_id"],
                    "name": item.get("name"),
                    "events": [builder.event_code(ev) for ev in item.get("events") or []],
                    # QL-28: TK dùng để đọc sự kiện/chuyển đổi tùy chỉnh của pixel (TK sở hữu hoặc TK đầu tiên được liên kết).
                    "adv": str(item.get("advertiser_id") or (sorted(builder.pixel_links(item)) or [""])[0]),
                }
                for item in pixels
            ],
            apps=[{"app_id": "app-demo-android", "name": "Demo Android", "platform": "ANDROID"}, {"app_id": "app-demo-ios", "name": "Demo iOS", "platform": "IOS"}],
            lead_forms=[{"form_id": "form-demo", "name": "Form liên hệ demo"}],
            catalogs=[{"catalog_id": "cat-demo", "name": "Catalog thời trang"}],
            stores=[{"store_id": "store-demo", "name": "Shop demo"}],
            shop_identities=_shop_identity_options(store.list_identities()),
            custom_identities=[
                row for row in store.list_identities() if (row.get("identity_type") or "") in ("", "CUSTOMIZED_USER")
            ],
            web_and_app_allowed=builder.web_and_app_allowed(),
        )

    @app.get("/templates")
    @feature_required("templates")
    def templates_list():
        rows = []
        for item in store.list_templates():
            rows.append({**item, "data": item.get("spec") or {}, "updated_at": item.get("updated_at") or item.get("created_at") or ""})
        return render_template("templates_list.html", templates=rows)

    @app.route("/wizard", methods=["GET", "POST"])
    @app.route("/campaigns/new", methods=["GET", "POST"])
    @app.route("/templates/<int:tid>", methods=["GET", "POST"])
    @feature_required("wizard")
    def template_edit(tid=None):
        stored = None
        if tid is not None:
            stored = store.get_template(tid)
            if not stored:
                abort(404)
        current = builder.TemplateData((stored or {}).get("spec")) if stored else builder.TemplateData()
        name = (stored or {}).get("name") or ""
        errors = []
        if request.method == "POST":
            current = builder.form_to_template(request.form)
            current.cover_media = (stored or {}).get("spec", {}).get("cover_media")
            fx_errors = _apply_budget_input_mode(current, (stored or {}).get("spec") or {}, request.form)
            fx_errors += _apply_carousel_uploads(current)
            fx_errors += _apply_music_upload(current)
            blobs, magic_errors = _read_new_videos()
            magic_errors = fx_errors + magic_errors
            cover_error = _apply_posted_cover(current)
            if cover_error:
                magic_errors.append(cover_error)
            has_video = bool(
                blobs
                or request.form.getlist("keep_videos")
                or (request.form.get("library_video") or "").strip()
                or current.video_id
            )
            if has_video and not current.video_id:
                current.video_id = "pending-video"
            name = (request.form.get("name") or "").strip()
            errors = magic_errors + builder.validate_template(current)
            if current.video_id == "pending-video":
                current.video_id = ""
            if not name:
                errors.insert(0, "Thiếu tên mẫu.")
            use_now = request.form.get("action") == "use" or not g.license.allows("templates")
            if use_now and not name:
                name = (request.form.get("campaign_name") or "Chiến dịch").strip()
                errors = [item for item in errors if item != "Thiếu tên mẫu."]
            upload_errors: list[str] = []
            if not errors:
                try:
                    upload_errors = _apply_posted_videos(current, blobs)
                except (AttributeError, TypeError):
                    upload_errors = ["TikTok trả dữ liệu tải lên không đúng định dạng."]
                if upload_errors:
                    errors = upload_errors
                    for message in upload_errors:
                        flash(message)
                    if any("không đúng định dạng" in message for message in upload_errors):
                        _remember_draft(_template_to_spec(current), name or "Chiến dịch")
            if not errors:
                _remember_draft(_template_to_spec(current), name)
                session["wizard_template_name"] = name
                if use_now:
                    flash("Đã áp dụng mẫu cho lần chạy này, không lưu vào thư viện.")
                    return redirect(url_for("bulk_prepare"))
                if tid is not None:
                    if not store.update_template(tid, name, current.as_dict()):
                        abort(404)
                    store.audit("update_template", f"{tid} {name}", _actor(), request.remote_addr or "")
                    flash("Đã cập nhật mẫu.")
                else:
                    store.save_template(name, current.as_dict())
                    store.audit("save_template", name, _actor(), request.remote_addr or "")
                    flash("Đã lưu mẫu.")
                return redirect(url_for("templates_list"))
        return render_template("template_edit.html", **_template_context(current, errors, name, tid))

    def _fold_query(text: str) -> str:
        import unicodedata

        folded = unicodedata.normalize("NFD", text or "")
        return "".join(ch for ch in folded if unicodedata.category(ch) != "Mn").casefold()

    def _targeting_limit() -> int:
        try:
            return min(200, max(1, int(request.args.get("limit") or 50)))
        except (TypeError, ValueError):
            return 50

    def _targeting_advertiser() -> str:
        posted = (request.args.get("advertiser_id") or "").strip()
        if posted:
            return posted
        selected = session.get("selected") or []
        if selected:
            return str(selected[0])
        rows = store.list_accounts()
        return str(rows[0]["advertiser_id"]) if rows else ""

    def _static_targeting() -> dict:
        from appconfig import targeting_static_path

        candidates = [targeting_static_path()]
        for item in candidates:
            if item.is_file():
                try:
                    return json.loads(item.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
        return {"countries": [], "languages": []}

    @app.get("/api/targeting/regions")
    @feature_required("wizard")
    def api_targeting_regions():
        query = _fold_query(request.args.get("q") or "")
        limit = _targeting_limit()
        placement = request.args.get("placement") or "tiktok"
        _, places = builder.placements_from_ui(placement if placement in ("tiktok", "automatic", "tiktok_pangle") else "tiktok")
        catalog, warning = None, ""
        try:
            catalog, warning = builder.load_targeting_catalog(
                store,
                client(),
                _targeting_advertiser(),
                effective_mode(),
                request.args.get("objective") or "TRAFFIC",
                places or ["PLACEMENT_TIKTOK"],
            )
        except Exception:
            catalog, warning = builder.fallback_catalog(), builder.FALLBACK_TARGETING_WARNING
        items = []
        seen = set()
        for row in (catalog or {}).get("regions") or []:
            code = str(row.get("region_code") or "")
            item = {
                "id": str(row.get("location_id") or ""),
                "name": row.get("name") or code,
                "region_code": code,
                "level": row.get("level") or ("COUNTRY" if code else ""),
                "parent_id": str(row.get("parent_id") or ""),
            }
            if not item["id"] or item["id"] in builder.mock_location_ids():
                continue
            blob = _fold_query(item["name"] + " " + code)
            if query and query not in blob:
                continue
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
        return jsonify({
            "ok": True,
            "fallback": bool((catalog or {}).get("fallback")),
            "warning": warning or "",
            "items": items[:limit],
        })

    @app.get("/api/targeting/languages")
    @feature_required("wizard")
    def api_targeting_languages():
        query = _fold_query(request.args.get("q") or "")
        limit = _targeting_limit()
        items = []
        for row in _static_targeting().get("languages") or []:
            blob = _fold_query(str(row.get("name") or "") + " " + str(row.get("id") or ""))
            if query and query not in blob:
                continue
            items.append({"id": row.get("id"), "name": row.get("name")})
        return jsonify({"ok": True, "items": items[:limit]})

    @app.get("/api/targeting/interests")
    @feature_required("wizard")
    def api_targeting_interests():
        query = _fold_query(request.args.get("q") or "")
        limit = _targeting_limit()
        catalog, warning = None, ""
        try:
            catalog, warning = builder.load_targeting_catalog(
                store,
                client(),
                _targeting_advertiser(),
                effective_mode(),
                "TRAFFIC",
                ["PLACEMENT_TIKTOK"],
            )
        except Exception:
            catalog, warning = builder.fallback_catalog(), builder.FALLBACK_TARGETING_WARNING
        items = []
        for row in (catalog or {}).get("interests") or []:
            name = row.get("name") or ""
            if query and query not in _fold_query(name + " " + str(row.get("parent_name") or "")):
                continue
            items.append({
                "id": str(row.get("id") or ""),
                "name": name,
                "parent_name": row.get("parent_name") or "",
                "level": row.get("level") or "",
            })
        return jsonify({
            "ok": True,
            "fallback": bool((catalog or {}).get("fallback")),
            "warning": warning or ((catalog or {}).get("warning") or ""),
            "items": items[:limit],
        })

    @app.get("/api/pixels")
    @feature_required("wizard")
    def api_pixels():
        ids = [part for part in (request.args.get("advertiser_ids") or "").split(",") if part]
        pixels = store.list_pixels()
        if not ids:
            ids = [row["advertiser_id"] for row in store.list_accounts()]
        return jsonify({"pixels": pixels, "accounts": [row for row in store.list_accounts() if row["advertiser_id"] in ids]})

    def _autofix_needs(spec, resolved, account, pixels, ident) -> list[str]:
        """Thiếu gì có thể tự liên kết: «pixel» (pixel BC chưa liên kết TKQC), «identity» (TKQC chưa có tài khoản TikTok)."""
        needs = []
        campaign = spec.get("campaign") or {}
        requirement = builder.pixel_requirement(
            campaign.get("objective_type") or "",
            (spec.get("adgroup") or {}).get("promotion_target_type") or "",
            campaign.get("campaign_product_source") or "",
        )
        # Như precheck_row: chỉ chặn khi TKQC không có pixel nào (có pixel khác thì tool tự dùng pixel đó).
        if requirement == "required" and not builder.resolve_pixel(resolved, account, pixels) and not builder.pixels_for_account(pixels, str(account["advertiser_id"])):
            needs.append("pixel")
        ad = resolved.get("ad") or {}
        if isinstance(ident, str) and str(ad.get("identity_type") or "") != "CUSTOMIZED_USER":
            needs.append("identity")
        return needs

    def _bc_tt_accounts(api, bc_id: str, cache: dict) -> list[dict]:
        if bc_id not in cache:
            rows: list[dict] = []
            for page in range(1, 11):
                data = api.bc_asset_get(bc_id, "TT_ACCOUNT", page) or {}
                chunk = data.get("list") or []
                rows.extend(row for row in chunk if isinstance(row, dict))
                info = data.get("page_info") or {}
                if not chunk or page >= int(info.get("total_page") or 1):
                    break
            cache[bc_id] = rows
        return cache[bc_id]

    @app.post("/bulk/autofix")
    @feature_required("asset_share")
    def bulk_autofix():
        """Tự liên kết pixel BC và tài khoản TikTok BC cho các TKQC bị chặn ở trang lên chiến dịch."""
        if _sandbox_notice():
            return jsonify({"ok": False, "error": "Không hỗ trợ trên Sandbox."}), 400
        ids = [part for part in (request.form.get("ids") or "").split(",") if part][:500]
        spec = _load_draft()
        if not spec or not ids:
            return jsonify({"ok": False, "error": "Thiếu mẫu hoặc tài khoản."}), 400
        try:
            api = client()
        except TikTokError as exc:
            return jsonify({"ok": False, "error": redact(str(exc))}), 400
        accounts = {str(row["advertiser_id"]): row for row in store.list_accounts()}
        # Pixel có thể đã được thêm tay trên TikTok sau lần Làm mới cuối: đọc lại trước khi liên kết.
        _refresh_account_pixels(_advs_missing_pixel(spec, ids))
        pixels = builder.PixelList(store.list_pixels())
        identities = store.list_identities()
        template_pixel = str((spec.get("adgroup") or {}).get("pixel_id") or "")
        template_identity = str((spec.get("ad") or {}).get("identity_id") or "")
        tt_cache: dict = {}
        pixel_plan: dict[tuple[str, str], list[str]] = {}
        results = {adv: {"advertiser_id": adv, "done": [], "errors": []} for adv in ids}
        new_identities: list[dict] = []
        for adv in ids:
            account = accounts.get(adv)
            if not account:
                results[adv]["errors"].append("Không thấy tài khoản.")
                continue
            resolved, _ = builder.spec_for_account(spec, account)
            needs = _autofix_needs(spec, resolved, account, pixels, builder.resolve_identity(resolved, account, identities))
            bcs = _memberships(account)
            if "pixel" in needs:
                bc_pixels = [row for row in pixels if str(row.get("bc_id") or "") in bcs and not row.get("advertiser_id")]
                pick = next((row for row in bc_pixels if str(row.get("pixel_id")) == template_pixel), None) or (bc_pixels[0] if bc_pixels else None)
                if pick:
                    pixel_plan.setdefault((str(pick["pixel_id"]), str(pick.get("bc_id") or "")), []).append(adv)
                else:
                    results[adv]["errors"].append("Business Center của TK này chưa có pixel nào để liên kết. Tạo pixel trong Events Manager của BC.")
            if "identity" in needs:
                linked = False
                last_error = ""
                for bc_id in bcs:
                    try:
                        found = _response_rows(api.identity_get(adv, "BC_AUTH_TT", bc_id), "identity_list", "list", dicts=True)
                        if not found:
                            tts = _bc_tt_accounts(api, bc_id, tt_cache)
                            if not tts:
                                continue
                            chosen = next((row for row in tts if str(row.get("asset_id")) == template_identity), tts[0])
                            api.bc_tt_account_assign(bc_id, str(chosen.get("asset_id")), adv)
                            found = _response_rows(api.identity_get(adv, "BC_AUTH_TT", bc_id), "identity_list", "list", dicts=True)
                        for row in found:
                            stamped = _stamp_identity(row, adv)
                            stamped.setdefault("identity_type", "BC_AUTH_TT")
                            stamped.setdefault("identity_authorized_bc_id", bc_id)
                            new_identities.append(stamped)
                        if found:
                            linked = True
                            results[adv]["done"].append("Đã liên kết tài khoản TikTok " + str(found[0].get("display_name") or found[0].get("identity_id")))
                            break
                    except TikTokError as exc:
                        last_error = redact(str(exc))
                if not linked:
                    results[adv]["errors"].append(
                        ("Chưa liên kết được tài khoản TikTok: " + last_error) if last_error
                        else "Business Center của TK này chưa có tài khoản TikTok nào. Thêm tài khoản TikTok vào BC trước."
                    )
        changed_pixels = False
        linked_advs: list[str] = []
        for (pixel_id, bc_id), advs in pixel_plan.items():
            try:
                _link_pixel(api, bc_id, pixel_id, advs)
            except TikTokError as exc:
                for adv in advs:
                    results[adv]["errors"].append("Chưa liên kết được pixel: " + redact(str(exc)))
                continue
            for row in pixels:
                if str(row.get("pixel_id")) == pixel_id:
                    row["linked_advertiser_ids"] = sorted(set(row.get("linked_advertiser_ids") or []) | set(advs))
                    name = row.get("name") or row.get("pixel_name") or pixel_id
            for adv in advs:
                results[adv]["done"].append(f"Đã liên kết pixel {name}")
            linked_advs.extend(advs)
            changed_pixels = True
        if changed_pixels:
            store.replace_pixels(pixels)
            # Lấy ID pixel thật (số) của TKQC vừa liên kết để nhóm quảng cáo dùng đúng pixel.
            _refresh_account_pixels(linked_advs)
        if new_identities:
            keys = {(str(r.get("advertiser_id")), str(r.get("identity_id"))) for r in new_identities}
            kept = [r for r in identities if (str(r.get("advertiser_id")), str(r.get("identity_id"))) not in keys]
            store.replace_identities(kept + new_identities)
        store.audit("bulk_autofix", f"{len(ids)} TK", _actor(), request.remote_addr or "")
        rows = list(results.values())
        return jsonify({"ok": True, "results": rows,
                        "fixed": sum(1 for r in rows if r["done"] and not r["errors"]),
                        "failed": sum(1 for r in rows if r["errors"])})

    @app.post("/wizard/share-pixel")
    @feature_required("asset_share")
    def share_pixel_to_accounts():
        if _sandbox_notice():
            return jsonify({"ok": False, "error": "không hỗ trợ trên Sandbox"}), 400
        pixel_id = request.form.get("pixel_id") or ""
        ids = request.form.getlist("advertiser_ids") or [part for part in (request.form.get("ids") or "").split(",") if part]
        pixel = next((row for row in store.list_pixels() if row["pixel_id"] == pixel_id), None)
        if not pixel or not ids:
            return jsonify({"ok": False, "error": "Thiếu pixel hoặc tài khoản."}), 400
        owner_bc = pixel.get("bc_id") or request.form.get("bc_id") or ""
        allowed, rejected, read_error = _share_allowed(str(owner_bc), list(ids))
        if not allowed:
            error = "Chỉ chia sẻ pixel cho tài khoản cùng Business Center."
            if read_error:
                error += f" Không đọc lại được TKQC của Business Center: {read_error}"
            return jsonify({"ok": False, "error": error, "rejected": rejected}), 400
        try:
            _link_pixel(client(), owner_bc, pixel_id, allowed)
        except TikTokError as exc:
            return jsonify({"ok": False, "error": redact(str(exc))}), 400
        links = set(pixel.get("linked_advertiser_ids") or [])
        links.update(allowed)
        pixel["linked_advertiser_ids"] = sorted(links)
        current = store.list_pixels()
        for row in current:
            if row["pixel_id"] == pixel_id:
                row["linked_advertiser_ids"] = pixel["linked_advertiser_ids"]
        store.replace_pixels(current)
        store.audit("pixel_share", pixel_id, _actor(), request.remote_addr or "")
        return jsonify({"ok": True, "linked_advertiser_ids": pixel["linked_advertiser_ids"]})

    _fresh_reads: dict[tuple[str, str], float] = {}

    def _due_for_refresh(kind: str, advs, ttl: float, limit: int) -> list[str]:
        """Lọc TKQC cần đọc lại: bỏ TK vừa đọc trong `ttl` giây, tối đa `limit` TK.
        Mở trang lên camp với 245 TKQC từng phải chờ 80–170 giây vì đọc lại kênh của mọi TK mỗi lần bấm."""
        now = time.time()
        wanted = [str(a) for a in dict.fromkeys(advs or []) if str(a)]
        if ttl > 0:
            wanted = [a for a in wanted if now - _fresh_reads.get((kind, a), 0.0) >= ttl]
        return wanted[:limit]

    def _mark_refreshed(kind: str, advs) -> None:
        now = time.time()
        for adv in advs:
            _fresh_reads[(kind, str(adv))] = now

    def _safe_store_write(what: str, fn) -> bool:
        """Ghi kết quả đọc lại vào máy. Lỗi ghi (vd ổ đĩa đầy) không được làm hỏng trang: giữ dữ liệu cũ."""
        try:
            fn()
            return True
        except sqlite3.OperationalError as exc:
            _log.warning("không ghi được %s vào máy: %s", what, exc)
            if "full" in str(exc).lower() and has_request_context():
                flash("Ổ đĩa máy tính gần đầy nên AdFlow không lưu được dữ liệu mới từ TikTok. "
                      "Hãy xoá bớt file trên ổ C rồi mở lại AdFlow. Dữ liệu đã lưu vẫn dùng được.")
            return False

    def _refresh_account_pixels(advs, budget: float = 25.0, ttl: float = 0.0, limit: int = 300) -> int:
        """Đọc /pixel/list/ ngay cho các TKQC (pixel thêm tay trên TikTok sau lần Làm mới cuối vẫn được nhận)."""
        from concurrent.futures import ThreadPoolExecutor, wait

        wanted = _due_for_refresh("pixel", advs, ttl, limit)
        if not wanted or _sandbox_notice():
            return 0
        try:
            api = client()
        except TikTokError:
            return 0
        accounts = {str(row["advertiser_id"]): row for row in store.list_accounts()}

        def one(adv: str):
            return adv, _response_rows(api.pixel_list(adv), "pixels", "list", dicts=True)

        pool = ThreadPoolExecutor(max_workers=8)
        futures = [pool.submit(one, adv) for adv in wanted]
        done, _pending = wait(futures, timeout=budget)
        pool.shutdown(wait=False, cancel_futures=True)
        found: dict[str, dict] = {}
        for future in done:
            try:
                adv, rows = future.result()
            except Exception as exc:  # TKQC lỗi quyền / mạng: bỏ qua, giữ pixel đã lưu
                _log.info("pixel refresh skipped: %s", redact(str(exc))[:200])
                continue
            _mark_refreshed("pixel", [adv])
            for row in rows:
                pid = str(row.get("pixel_id") or "").strip()
                if not pid:
                    continue
                prev = found.get(pid)
                if prev is None:
                    item = dict(row)
                    item["advertiser_id"] = adv
                    item["bc_id"] = str((accounts.get(adv) or {}).get("bc_id") or "")
                    item["linked_advertiser_ids"] = [adv]
                    found[pid] = item
                else:
                    prev["linked_advertiser_ids"] = sorted(set(prev.get("linked_advertiser_ids") or []) | {adv})
        if found and not _safe_store_write("pixel", lambda: store.replace_pixels(merge_pixel_rows(store.list_pixels(), found))):
            return 0
        return len(found)

    def _refresh_account_identities(advs, budget: float = 20.0, ttl: float = 0.0, limit: int = 300) -> int:
        """Đọc lại kênh TikTok (identity) ngay từ TikTok cho các TKQC sắp chạy: cập nhật quyền đăng bài
        (can_push_video, available_status) và thêm kênh mới. Chỉ gộp, không xoá kênh đã lưu khi TikTok trả thiếu."""
        from concurrent.futures import ThreadPoolExecutor, wait

        wanted = _due_for_refresh("identity", advs, ttl, limit)
        if not wanted or _sandbox_notice():
            return 0
        try:
            api = client()
        except TikTokError:
            return 0

        def one(adv: str):
            return adv, _response_rows(api.identity_get(adv), "identity_list", "list", dicts=True)

        pool = ThreadPoolExecutor(max_workers=8)
        futures = [pool.submit(one, adv) for adv in wanted]
        done, _pending = wait(futures, timeout=budget)
        pool.shutdown(wait=False, cancel_futures=True)
        fresh: dict[tuple[str, str], dict] = {}
        for future in done:
            try:
                adv, rows = future.result()
            except Exception as exc:
                _log.info("identity refresh skipped: %s", redact(str(exc))[:200])
                continue
            _mark_refreshed("identity", [adv])
            for row in rows:
                stamped = _stamp_identity(row, adv)
                key = (str(stamped.get("advertiser_id")), str(stamped.get("identity_id") or ""))
                if key[1]:
                    fresh[key] = stamped
        if not fresh:
            return 0
        merged = []
        for row in store.list_identities():
            key = (str(row.get("advertiser_id")), str(row.get("identity_id") or ""))
            if key in fresh:
                merged.append({**row, **fresh.pop(key)})
            else:
                merged.append(row)
        if not _safe_store_write("kênh", lambda: store.replace_identities(merged + list(fresh.values()))):
            return 0
        return len(merged)

    def _advs_missing_pixel(spec, advs) -> list[str]:
        campaign = (spec or {}).get("campaign") or {}
        requirement = builder.pixel_requirement(
            campaign.get("objective_type") or "",
            ((spec or {}).get("adgroup") or {}).get("promotion_target_type") or "",
            campaign.get("campaign_product_source") or "",
        )
        if requirement == "hidden":
            return []
        pixels = builder.PixelList(store.list_pixels())
        return [str(adv) for adv in advs if not builder.pixels_for_account(pixels, str(adv))]

    def _pixel_code(api, pixel_id) -> str:
        pid = str(pixel_id or "").strip()
        row = next((r for r in store.list_pixels() if str(r.get("pixel_id")) == pid), None) or {}
        code = str(row.get("pixel_code") or "").strip()
        if code:
            return code
        for adv in sorted(builder.pixel_links(row)) if row else []:
            try:
                rows = _response_rows(api.pixel_list(adv), "pixels", "list", dicts=True)
            except TikTokError:
                continue
            for item in rows:
                if str(item.get("pixel_id")) == pid and item.get("pixel_code"):
                    return str(item["pixel_code"])
        return pid if _looks_like_pixel_code(pid) else ""

    def _link_pixel(api, bc_id, pixel_id, advs, relation: str = "LINK"):
        """/bc/pixel/link/update/ nhận pixel_code (mã chữ của pixel), không nhận pixel_id."""
        code = _pixel_code(api, pixel_id)
        if not code:
            raise TikTokError("Không tìm được mã pixel (pixel_code). Bấm «Làm mới» rồi thử lại.")
        return api.bc_pixel_link_update(
            {"bc_id": str(bc_id or ""), "pixel_code": code, "advertiser_ids": [str(a) for a in advs], "relation_status": relation}
        )

    @app.post("/api/pixels/reload")
    @feature_required("wizard")
    def pixels_reload():
        """Đọc Pixel ngay từ TikTok cho ô Pixel của mẫu: Pixel cấp BC + /pixel/list/ của TKQC (song song).

        Không phụ thuộc bước Làm mới (BC hàng trăm TKQC chạy cả chục phút và hay bị ngắt giữa chừng)
        và trả lỗi thẳng về trang thay vì im lặng.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        if _sandbox_notice():
            return jsonify({"ok": False, "error": "Không hỗ trợ trên Sandbox."}), 400
        try:
            api = client()
        except TikTokError as exc:
            return jsonify({"ok": False, "error": redact(str(exc))}), 400
        import accstatus

        secret = store.read_token("live")
        stage = (request.form.get("stage") or "all").strip()
        selected = [str(item) for item in (session.get("selected") or [])]
        accounts = [row for row in store.list_accounts() if not selected or str(row["advertiser_id"]) in selected]
        if not selected:
            # Chưa chọn TKQC: chỉ đọc TKQC đang hoạt động (TKQC bị hạn chế/vô hiệu không chạy được quảng cáo).
            accounts = [row for row in accounts if accstatus.is_active(row.get("status"))]
        if stage == "bc":
            accounts = []
        bc_ids = sorted({str(row["bc_id"]) for row in store.list_bcs() if row.get("bc_id")}) if stage != "accounts" else []
        found: dict[str, dict] = {}
        errors: list[str] = []
        bc_found = 0
        for bc_id in bc_ids:
            try:
                for item in _collect_bc_pixels(api, bc_id):
                    found.setdefault(item["pixel_id"], item)
                    bc_found += 1
            except TikTokError as exc:
                errors.append(f"BC {bc_id}: {_safe_detail(exc, secret)}")
        deadline = time.time() + 150
        read = 0
        failed = 0

        def one(adv: str) -> list[dict]:
            data = api.pixel_list(adv)
            rows = _response_rows(data, "pixels", "list", dicts=True)
            out = []
            for row in rows:
                if isinstance(row, dict):
                    item = dict(row)
                    item["advertiser_id"] = adv
                    out.append(item)
            return out

        acc_by_id = {str(row["advertiser_id"]): row for row in accounts}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(one, adv): adv for adv in acc_by_id}
            for future in as_completed(futures):
                adv = futures[future]
                try:
                    rows = future.result()
                    read += 1
                except TikTokError as exc:
                    failed += 1
                    if len(errors) < 5:
                        errors.append(f"TKQC {adv}: {_safe_detail(exc, secret)}")
                    rows = []
                except Exception as exc:  # pragma: no cover - mạng chập chờn
                    failed += 1
                    if len(errors) < 5:
                        errors.append(f"TKQC {adv}: {_safe_detail(exc, secret)}")
                    rows = []
                for item in rows:
                    item["bc_id"] = str((acc_by_id.get(adv) or {}).get("bc_id") or "")
                    prev = found.get(str(item.get("pixel_id") or ""))
                    if prev is None:
                        found[str(item.get("pixel_id") or "")] = item
                    else:
                        links = set(prev.get("linked_advertiser_ids") or [])
                        if prev.get("advertiser_id"):
                            links.add(str(prev["advertiser_id"]))
                        links.add(adv)
                        prev["linked_advertiser_ids"] = sorted(links)
                if time.time() > deadline:
                    for other in futures:
                        other.cancel()
                    errors.append(f"Hết thời gian: mới đọc {read}/{len(acc_by_id)} TKQC. Bấm lại để đọc tiếp.")
                    break
        # Gộp với Pixel đã lưu (không xoá Pixel cũ khi lần này đọc thiếu).
        store.replace_pixels(merge_pixel_rows(store.list_pixels(), found))
        pixels = store.list_pixels()
        store.audit("pixels_reload", f"{len(found)} pixel, {read}/{len(acc_by_id)} TKQC, {len(errors)} lỗi", _actor(), request.remote_addr or "")
        return jsonify(
            {
                "ok": True,
                "found": len(found),
                "bc_pixels": bc_found,
                "accounts_read": read,
                "accounts_total": len(acc_by_id),
                "accounts_failed": failed,
                "stage": stage,
                "scope": "selected" if selected else "active",
                "errors": errors,
                "pixels": [
                    {
                        "pixel_id": str(item["pixel_id"]),
                        "name": item.get("name") or item.get("pixel_name") or "",
                        "events": [builder.event_code(ev) for ev in item.get("events") or []],
                        "adv": str(item.get("advertiser_id") or (sorted(builder.pixel_links(item)) or [""])[0]),
                        "linked": sorted(builder.pixel_links(item)),
                    }
                    for item in pixels
                ],
            }
        )

    @app.post("/api/dry-run")
    @feature_required("wizard")
    def api_dry_run():
        spec = builder.spec_from_form(request.form) if request.form else (request.get_json(silent=True) or {}).get("spec")
        if isinstance(spec, dict) and "campaign" in spec:
            parsed = spec
        else:
            parsed = builder.spec_from_form(request.form)
        errors = builder.validate(parsed)
        sample = (session.get("selected") or ["0"])[0]
        from guard import Verdict, check_spec, load_guard

        account = next((row for row in store.list_accounts() if row["advertiser_id"] == sample), {"advertiser_id": sample, "currency": ""})
        resolved, budget_error = builder.spec_for_account(parsed, account)
        if budget_error:
            errors = list(errors) + [budget_error]
        checked = resolved if not budget_error else parsed
        _pixel, event_error = builder.resolve_pixel_event(
            checked,
            account,
            builder.PixelList(store.list_pixels()),
            (request.form.get("pixel_id") or "").strip(),
            (request.form.get("optimization_event") or "").strip(),
        )
        if event_error:
            errors = list(errors) + [event_error]
        bodies = {}
        if not errors:
            version = session.get("wizard_draft_id") or "preview"
            bodies = _stamp_bodies(builder.payloads(sample, checked), version, sample, 0)
        verdict = check_spec(load_guard(store), checked, account) if not budget_error else Verdict("block", [budget_error])
        return jsonify({"ok": not errors, "errors": errors, "payloads": bodies, "guard": {"status": verdict.status, "reasons": verdict.reasons}})

    @app.post("/bulk/row-check")
    @feature_required("bulk")
    def bulk_row_check():
        """Chặn / mở một dòng theo pixel và sự kiện đang chọn. Không ghi nháp, không đổi pixel."""
        spec = _load_draft()
        adv = (request.form.get("advertiser_id") or "").strip()
        if not spec or not adv:
            return jsonify({"ok": False, "blocked": True, "errors": ["Không còn mẫu nháp."]}), 400
        account = next((row for row in store.list_accounts() if str(row["advertiser_id"]) == adv), None)
        if account is None:
            return jsonify({"ok": False, "blocked": True, "errors": ["Không có tài khoản này."]}), 400
        _refresh_account_pixels(_advs_missing_pixel(spec, [adv]), budget=10.0)
        pixels = builder.PixelList(store.list_pixels())
        identities = store.list_identities()
        posted_pixel = (request.form.get("pixel_id") or "").strip()
        posted_event = (request.form.get("event") or "").strip()
        account_spec, budget_error = builder.spec_for_account(spec, account)
        errors: list[str] = []
        chosen_id = ""
        if budget_error:
            errors.append(budget_error)
        else:
            ident = builder.resolve_identity(account_spec, account, identities)
            if isinstance(ident, str):
                errors.append(ident)
            chosen, event_error = builder.resolve_pixel_event(
                account_spec, account, pixels, posted_pixel, posted_event
            )
            if event_error:
                errors.append(event_error)
            elif chosen:
                chosen_id = str(chosen.get("pixel_id") or "")
                group = account_spec.setdefault("adgroup", {})
                group["pixel_id"] = chosen_id
                group["pixel_by_account"] = {adv: chosen_id}
                if posted_event:
                    group["optimization_event"] = posted_event
            if not event_error:
                for item in builder.precheck_row(account_spec, account, pixels, identities)["errors"]:
                    if item not in errors:
                        errors.append(item)
        return jsonify(
            {
                "ok": True,
                "blocked": bool(errors),
                "errors": errors,
                "pixel_id": chosen_id or posted_pixel,
                "event": posted_event,
            }
        )

    @app.route("/bulk/prepare", methods=["GET", "POST"])
    @app.route("/bulk_mapping", methods=["GET", "POST"])
    @app.route("/bulk-mapping", methods=["GET", "POST"])
    @feature_required("bulk")
    def bulk_prepare():
        if request.method == "POST":
            chosen = request.form.getlist("ids") or request.form.getlist("advertiser_ids")
            if chosen:
                session["selected"] = chosen
            template_id = request.form.get("template_id") or ""
            if template_id.isdigit():
                stored = store.get_template(int(template_id))
                if stored:
                    spec = stored.get("spec") or {}
                    if "campaign" in spec:
                        ready = spec
                    else:
                        ready = _template_to_spec(builder.TemplateData(spec))
                    _remember_draft(ready, stored.get("name") or "Mẫu")
                    session["wizard_template_id"] = int(template_id)
                    session["wizard_template_name"] = stored.get("name") or "Mẫu"
        spec = _load_draft()
        if spec is None:
            flash("Không còn mẫu nháp. Hãy tạo lại từ wizard. Không có chiến dịch nào được tạo.")
            spec = builder.empty_spec()
        selected = session.get("selected") or []
        accounts = [row for row in store.list_accounts() if not selected or row["advertiser_id"] in selected]
        # Trang ghép TKQC: chỉ đọc lại TK chưa đọc gần đây (pixel 2 phút, kênh 10 phút), tối đa 40 TK, chờ tối đa ~10 giây/loại.
        _refresh_account_pixels(_advs_missing_pixel(spec, [row["advertiser_id"] for row in accounts]), budget=10.0, ttl=120.0, limit=40)
        _refresh_account_identities([row["advertiser_id"] for row in accounts], budget=10.0, ttl=600.0, limit=40)
        pixels = builder.PixelList(store.list_pixels())
        identities = store.list_identities()
        opts = []
        for account in accounts:
            resolved, budget_error = builder.spec_for_account(spec, account)
            check = builder.precheck_row(spec, account, pixels, identities)
            from guard import check_spec, load_guard

            if not budget_error:
                verdict = check_spec(load_guard(store), resolved, account)
                if verdict.status == "block":
                    check["errors"].extend(verdict.reasons)
                elif verdict.status == "warn":
                    check["warnings"].extend(verdict.reasons)
            ident = builder.resolve_identity(resolved, account, identities)
            owned = builder.pixels_for_account(pixels, str(account["advertiser_id"]))
            fix = _autofix_needs(spec, resolved, account, pixels, ident)
            opts.append(
                {
                    "advertiser_id": account["advertiser_id"],
                    "name": account.get("name") or "",
                    "currency": account.get("currency") or "?",
                    "pixels": [
                        {
                            "pixel_id": item.get("pixel_id"),
                            "pixel_name": item.get("name") or item.get("pixel_name"),
                            "activity_status": item.get("activity_status") or "",
                            "events": [builder.event_code(ev) for ev in item.get("events") or []],
                        }
                        for item in owned
                    ],
                    "identities": [item for item in identities if str(item.get("advertiser_id")) == str(account["advertiser_id"])],
                    "errors": check["warnings"],
                    "precheck": check["errors"],
                    "fix": fix,
                    "auto": {
                        "pixel_id": str((builder.resolve_pixel_event(spec, account, pixels)[0] or {}).get("pixel_id") or ""),
                        "optimization_event": (spec.get("adgroup") or {}).get("optimization_event") or "",
                        "identity_id": ident.get("identity_id") if isinstance(ident, dict) else "",
                    },
                }
            )
        view = _labels().merged_template(spec)
        campaign = spec.get("campaign") or {}
        pixel_req = builder.pixel_requirement(
            campaign.get("objective_type") or "",
            (spec.get("adgroup") or {}).get("promotion_target_type") or "",
            campaign.get("campaign_product_source") or "",
        )
        # Lỗi thật V1 (28/11): mẫu Thu thập khách hàng tiềm năng dùng pixel «KUME lOVE tiktok» không thuộc 10 TKQC
        # của khách → 10/10 bị chặn, trang không có cột Pixel để chọn và không có cách sửa tại chỗ.
        share = None
        template_pixel_id = str((spec.get("adgroup") or {}).get("pixel_id") or "")
        template_pixel = next((row for row in pixels if str(row.get("pixel_id") or "") == template_pixel_id), None)
        if pixel_req == "required" and template_pixel:
            owner_bc = str(template_pixel.get("bc_id") or "")
            blocked_ids = [o["advertiser_id"] for o in opts if any("không thuộc TK này" in e for e in o["precheck"])]
            by_id = {row["advertiser_id"]: row for row in accounts}
            can_share = [adv for adv in blocked_ids if owner_bc and owner_bc in _memberships(by_id.get(adv) or {})]
            if owner_bc and len(can_share) < len(blocked_ids) and not _sandbox_notice():
                # TK mới vào BC của pixel sau lần Đồng bộ cuối: đọc lại danh sách TK của BC đó (nhanh) rồi kiểm lại.
                try:
                    _refresh_bc_accounts(client(), owner_bc)
                except TikTokError as exc:
                    _log.info("bc account refresh skipped: %s", redact(str(exc))[:200])
                else:
                    fresh = {row["advertiser_id"]: row for row in store.list_accounts()}
                    can_share = [adv for adv in blocked_ids if owner_bc in _memberships(fresh.get(adv) or {})]
            if blocked_ids:
                share = {
                    "pixel_id": template_pixel_id,
                    "name": template_pixel.get("name") or template_pixel.get("pixel_name") or template_pixel_id,
                    "bc_id": owner_bc,
                    "ids": can_share,
                    "blocked": len(blocked_ids),
                    "allowed": g.license.allows("asset_share"),
                }
        fixable = [o["advertiser_id"] for o in opts if o["fix"]]
        return render(
            "bulk_mapping.html",
            autofix={"ids": fixable, "allowed": g.license.allows("asset_share"),
                     "pixel": sum(1 for o in opts if "pixel" in o["fix"]), "identity": sum(1 for o in opts if "identity" in o["fix"])},
            tpl={"id": session.get("wizard_template_id") or 0, "name": session.get("wizard_template_name") or "Chiến dịch"},
            t=view,
            opts=opts,
            show_pixel=pixel_req != "hidden",
            show_event=(view.get("objective") if isinstance(view, dict) else getattr(view, "objective", "")) == "WEB_CONVERSIONS",
            share=share,
            ev_goal=(spec.get("adgroup") or {}).get("optimization_goal") or "",
        )

    @app.post("/bulk")
    @app.post("/bulk/start")
    @app.post("/run-real")
    @feature_required("bulk")
    def bulk_start():
        spec = _load_draft()
        if request.form.get("campaign_name"):
            spec = builder.spec_from_form(request.form)
            _remember_draft(spec, spec.get("campaign", {}).get("campaign_name") or "Chiến dịch")
        if not spec or not (spec.get("campaign") or {}).get("campaign_name"):
            flash("Không còn mẫu nháp. Hãy tạo lại từ wizard. Không có chiến dịch nào được tạo.")
            return redirect(url_for("template_edit"))
        explicit_run = request.form.get("action") == "run" or request.path == "/run-real"
        if request.form.get("action") == "dry_run" or request.form.get("dry_run") in ("1", "on", "true"):
            dry_run = True
        elif explicit_run:
            dry_run = False
        else:
            dry_run = True
        posted_adv = request.form.getlist("adv")
        posted_ids = request.form.getlist("ids")
        posted_enabled = request.form.getlist("enabled") or request.form.getlist("advertiser_ids")
        if posted_adv:
            enabled = [adv for adv in posted_adv if request.form.get(f"include_{adv}")]
        elif posted_ids or posted_enabled:
            enabled = list(posted_ids or posted_enabled)
        else:
            enabled = []
        accounts = {row["advertiser_id"]: row for row in store.list_accounts()}
        if posted_adv or posted_ids or posted_enabled:
            enabled = [adv for adv in enabled if adv in accounts]
        if not dry_run:
            _refresh_account_pixels(_advs_missing_pixel(spec, enabled), ttl=120.0)
            _refresh_account_identities(enabled, ttl=600.0)
        pixel_rows = builder.PixelList(store.list_pixels())
        identities = store.list_identities()
        from guard import check_spec, load_guard

        guard_config = load_guard(store)
        items = []
        guard_verdicts = []
        skipped: list[str] = []
        selected_budgets: list[float | None] = []
        for adv_id in enabled:
            account = accounts.get(adv_id) or {"advertiser_id": adv_id, "currency": ""}
            preview, preview_error = builder.spec_for_account(spec, account)
            amount = None
            if not preview_error:
                level = preview.get("campaign") if (preview.get("campaign") or {}).get("budget_optimize_on") else preview.get("adgroup")
                try:
                    number = float((level or {}).get("budget") or 0)
                except (TypeError, ValueError):
                    number = 0
                amount = number if number > 0 else None
            selected_budgets.append(amount)
        for index, adv_id in enumerate(enabled):
            account = accounts.get(adv_id) or {"advertiser_id": adv_id, "currency": ""}
            account_spec, budget_error = builder.spec_for_account(spec, account)
            if budget_error:
                skipped.append(f"{account.get('name') or adv_id}: {budget_error}")
                continue
            posted_identity = (request.form.get(f"identity_{adv_id}") or "").strip()
            ident = builder.resolve_identity(account_spec, account, identities, posted=posted_identity or None)
            if isinstance(ident, str):
                skipped.append(f"{account.get('name') or adv_id}: {ident}")
                continue
            account_spec.setdefault("ad", {})
            account_spec["ad"]["identity_type"] = ident["identity_type"]
            account_spec["ad"]["identity_id"] = ident["identity_id"]
            account_spec["ad"]["identity_authorized_bc_id"] = ident.get("identity_authorized_bc_id") or ""
            posted_pixel = (request.form.get(f"pixel_{adv_id}") or "").strip()
            wanted_event = (request.form.get(f"event_{adv_id}") or "").strip() or str(
                (account_spec.get("adgroup") or {}).get("optimization_event") or ""
            )
            chosen, event_error = builder.resolve_pixel_event(account_spec, account, pixel_rows, posted_pixel, wanted_event)
            if event_error:
                skipped.append(f"{account.get('name') or adv_id}: {event_error}")
                continue
            chosen_pixel = str((chosen or {}).get("pixel_id") or "")
            if chosen_pixel:
                account_spec.setdefault("adgroup", {})["pixel_id"] = chosen_pixel
                account_spec["adgroup"]["pixel_by_account"] = {adv_id: chosen_pixel}
                account_spec["adgroup"]["optimization_event"] = wanted_event
            row_errors = builder.precheck_row(account_spec, account, pixel_rows, identities)["errors"]
            if row_errors:
                skipped.append(f"{account.get('name') or adv_id}: {row_errors[0]}")
                continue
            peers = [value for other, value in zip(enabled, selected_budgets) if other != adv_id and value]
            verdict = check_spec(guard_config, account_spec, account, peers=peers)
            guard_verdicts.append(verdict)
            if verdict.status == "block":
                skipped.append(f"{account.get('name') or adv_id}: {' '.join(verdict.reasons)}")
                continue
            resolved = builder.resolve_pixel(account_spec, account, pixel_rows)
            items.append(
                {
                    "advertiser_id": adv_id,
                    "bc_id": account.get("bc_id") or "",
                    "overrides": {
                        "_item_index": len(items),
                        "campaign_name": (request.form.get(f"name_{adv_id}") or "").strip(),
                        "budget": str(
                            (account_spec.get("campaign") or {}).get("budget")
                            if (account_spec.get("campaign") or {}).get("budget_optimize_on")
                            else (account_spec.get("adgroup") or {}).get("budget")
                            or ""
                        ),
                        "landing_page_url": (request.form.get(f"url_{adv_id}") or "").strip(),
                        "pixel_id": chosen_pixel or (resolved["pixel_id"] if resolved else ""),
                        "optimization_event": str((account_spec.get("adgroup") or {}).get("optimization_event") or ""),
                        "identity_type": ident["identity_type"],
                        "identity_id": ident["identity_id"],
                        "identity_authorized_bc_id": ident.get("identity_authorized_bc_id") or "",
                    },
                }
            )
        if not items:
            detail = "; ".join(skipped[:8])
            flash(("Không có tài khoản nào sẵn sàng. " + detail).strip() if enabled else "Chưa chọn tài khoản.")
            return redirect(url_for("bulk_prepare"))
        if skipped:
            flash("Bỏ qua: " + "; ".join(skipped[:8]))
        if not dry_run:
            import guard as guard_mod

            refusal = guard_mod.authorize_money_write(
                [verdict for verdict in guard_verdicts if verdict.status != "block"],
                confirmed=request.form.get("guard_confirm") == "1",
                store=store,
            )
            if refusal:
                flash(refusal)
                return redirect(url_for("bulk_prepare"))
        if not dry_run and store.get_setting("launch_halt") == "1":
            flash("Đang dừng khẩn cấp. Quản trị phải bỏ chặn trước khi tạo chiến dịch.")
            return redirect(url_for("bulk_prepare"))
        message = guard_account_count(len(items))
        if message:
            flash(message)
            return redirect(url_for("bulk_prepare"))
        saved_name = (session.get("wizard_template_name") or "").strip()
        posted_name = (request.form.get("job_name") or "").strip()
        if posted_name and "{" not in posted_name:
            name = posted_name
        elif saved_name and "{" not in saved_name:
            name = saved_name
        else:
            name = posted_name or saved_name or (spec["campaign"].get("campaign_name") or "Chiến dịch")
        draft_id = session.get("wizard_draft_id") or ""
        if not dry_run:
            if not store.claim_launch(draft_id):
                flash("Mẫu nháp đã được dùng để tạo thật. Không tạo thêm chiến dịch.")
                return redirect(url_for("template_edit"))
            session.pop("wizard_draft_id", None)
        try:
            job_id = jobs.enqueue(
                name,
                spec,
                items,
                dry_run=dry_run,
                launch_version="" if dry_run else draft_id,
                name_version=draft_id if dry_run else "",
            )
        except Exception:
            if not dry_run:
                store.release_launch(draft_id)
            raise
        if dry_run and draft_id:
            store.set_setting(f"job_draft:{job_id}", draft_id)
        elif not dry_run:
            store.complete_launch(draft_id, job_id)
            store.delete_wizard_draft(draft_id)
        store.audit("bulk" if dry_run else "run-real", f"job {job_id}", _actor(), request.remote_addr or "")
        flash("Đã tạo tác vụ kiểm tra." if dry_run else "Đã chạy tạo chiến dịch thật.")
        return redirect(url_for("job_view", jid=job_id))

    @app.get("/jobs")
    @feature_required("bulk")
    def jobs_list():
        rows = []
        for job in store.list_jobs():
            job["ok"] = job.get("success_count") or 0
            job["failed"] = job.get("failed_count") or 0
            job["template_name"] = _display_job_name(job, store)
            rows.append(job)
        return render("jobs_list.html", jobs=rows, launch_halted=store.get_setting("launch_halt") == "1")

    def _job_view_template(spec: dict):
        return _labels().merged_template(spec or {})

    @app.get("/jobs/<int:jid>")
    @feature_required("bulk")
    def job_view(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        job["template_name"] = _display_job_name(job, store)
        version = store.get_setting(f"job_draft:{jid}") or store.get_setting(f"job_version:{jid}") or ""
        promoted = store.get_setting(f"launched:{version}") if version else ""
        covered = store.covered_advertisers(version) if version else set()
        followup = []
        recheck = []
        for item in job["items"]:
            if item["status"] != "success" or str(item["advertiser_id"]) in covered:
                continue
            claim = store.get_launch_claim(version, str(item["advertiser_id"])) if version else None
            if claim and claim.get("status") == "unknown":
                recheck.append(item)
            else:
                followup.append(item)
        conflicts = []
        if version:
            for item in job["items"]:
                claim = store.get_launch_claim(version, str(item["advertiser_id"]))
                if claim and claim.get("status") == "conflict":
                    conflicts.append({"advertiser_id": item["advertiser_id"], "error": item.get("error") or ""})
        # Cảnh báo Budget Guard cho nút «Tạo thật» / «Chạy lại»: trước đây server đòi «xác nhận lần 2»
        # nhưng trang không có ô nào để xác nhận, nên mẫu có ngân sách dưới mức tối thiểu không tạo được.
        guard_warnings: list[str] = []
        try:
            import guard as guard_mod

            if job.get("dry_run"):
                ready_items = [item for item in job["items"] if item["status"] == "success"]
            else:  # lượt tạo thật: chỉ các TK nút «Chạy lại các tài khoản lỗi» sẽ gửi lại
                ready_items = [item for item in job["items"] if item["status"] == "failed"]
            names = {row["advertiser_id"]: row.get("name") or row["advertiser_id"] for row in store.list_accounts()}
            if ready_items:
                for item, verdict in zip(ready_items, guard_mod.verdicts_for_launch(store, job.get("spec") or {}, ready_items)):
                    if verdict.status == "warn":
                        label = names.get(str(item["advertiser_id"])) or str(item["advertiser_id"])
                        guard_warnings.append(f"{label}: " + " ".join(verdict.reasons or []))
        except Exception:  # chỉ để hiển thị; server vẫn kiểm lại khi gửi
            _log.info("guard preview failed on job %s", jid, exc_info=True)
        return render(
            "job_view.html",
            job=job,
            guard_warnings=guard_warnings,
            t=_job_view_template(job.get("spec") or {}),
            promoted_job_id=promoted if promoted.isdigit() else "",
            launch_pending=str(promoted).startswith("pending"),
            followup_count=len(followup) if promoted.isdigit() else 0,
            recheck_count=len(recheck) if promoted.isdigit() else 0,
            conflicts=conflicts,
            launch_halted=store.get_setting("launch_halt") == "1",
        )

    @app.get("/api/jobs/<int:jid>")
    @feature_required("bulk")
    def job_api(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        names = {row["advertiser_id"]: row for row in store.list_accounts()}
        summary: dict[str, int] = {}
        items = []
        for index, item in enumerate(job["items"], start=1):
            if item["status"] == "success" and (item.get("result") or {}).get("unconfirmed"):
                status = "unconfirmed"
            elif item["status"] == "success":
                status = "ok" if job.get("dry_run") else "done"
            else:
                status = {"running": "checking"}.get(item["status"], item["status"])
            summary[status] = summary.get(status, 0) + 1
            result = item.get("result") or {}
            created = result.get("created") or {}
            payloads = result.get("payloads") or {}
            sent_name = str((payloads.get("campaign") or {}).get("campaign_name") or "")
            account = names.get(item["advertiser_id"]) or {}
            note = item["error"] or ""
            if job.get("dry_run") and sent_name and not note:
                note = f"Tên gửi TikTok: {sent_name}"
            warning = str(result.get("warning") or "")
            items.append(
                {
                    "id": item["id"],
                    "idx": index,
                    "advertiser_id": item["advertiser_id"],
                    "account_name": account.get("name") or item["advertiser_id"],
                    "currency": account.get("currency") or "",
                    "status": status,
                    "error": item["error"],
                    "campaign_id": created.get("campaign_id") or "",
                    "adgroup_id": created.get("adgroup_id") or "",
                    "ad_ids": created.get("ad_ids") or [],
                    "error_vi": note,
                    "warning": warning,
                    "campaign_name": sent_name,
                    "error_raw": "",
                }
            )
        version = store.get_setting(f"job_version:{jid}") or ""
        wait_note = ""
        if version:
            for item in job["items"]:
                claim = store.get_launch_claim(version, str(item["advertiser_id"])) or {}
                left = _seconds_until(str(claim.get("late_until") or ""))
                if left and left > 0:
                    wait_note = f"Đang chờ request trước đó có thể vẫn tới TikTok (còn khoảng {int(left) + 1} giây). Chưa tạo thêm."
                    break
            if not wait_note and store.late_reconcile_active(version):
                wait_note = "Đang đối soát trễ. Bản tới muộn sẽ được tắt, rồi bật lại nếu mẫu chọn bật."
        reenable_state = store.get_setting(f"reenable_state:{jid}") or ""
        if reenable_state == "pending":
            reenable_note = "Đang bật lại các object tới muộn."
        elif reenable_state == "done":
            reenable_note = "Đã bật lại xong."
        else:
            reenable_note = ""
        return jsonify(
            {
                "id": job["id"],
                "status": job["status"],
                "dry_run": job["dry_run"],
                "wait_note": wait_note,
                "reenable_state": reenable_state,
                "reenable_note": reenable_note,
                "running": job["status"] in ("queued", "running"),
                "summary": summary,
                "items": items,
            }
        )

    @app.get("/jobs/<int:jid>/export.csv")
    @feature_required("bulk")
    def job_export(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["item_id", "advertiser_id", "status", "error", "result"])
        for item in job["items"]:
            writer.writerow([csv_cell(item["id"]), csv_cell(item["advertiser_id"]), csv_cell(item["status"]), csv_cell(item["error"] or ""), csv_cell(json.dumps(item["result"], ensure_ascii=False))])
        data = io.BytesIO(buffer.getvalue().encode("utf-8-sig"))
        return send_file(data, mimetype="text/csv", as_attachment=True, download_name=f"job-{jid}.csv")

    @app.post("/jobs/<int:jid>/resolve")
    @admin_required
    def job_resolve(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        version = store.get_setting(f"job_version:{jid}") or store.get_setting(f"job_draft:{jid}") or ""
        advertiser_id = (request.form.get("advertiser_id") or "").strip()
        campaign_id = (request.form.get("campaign_id") or "").strip()
        adgroup_id = (request.form.get("adgroup_id") or "").strip()
        ad_id = (request.form.get("ad_id") or "").strip()
        advertisers = {str(item["advertiser_id"]) for item in job["items"]}
        claim = store.get_launch_claim(version, advertiser_id) if version and advertiser_id else None
        if advertiser_id not in advertisers or not claim or claim.get("status") != "conflict":
            flash("Chỉ ghi nhận khi tài khoản thuộc lượt chạy này và đang trùng dấu. Chưa ghi nhận.")
            return redirect(url_for("job_view", jid=jid))
        if not campaign_id:
            flash("Cần campaign ID đúng của tài khoản đó. Chưa ghi nhận.")
            return redirect(url_for("job_view", jid=jid))
        try:
            owned = jobs.runner.owns(advertiser_id, {"campaign_id": campaign_id, "adgroup_id": adgroup_id, "ad_ids": [ad_id] if ad_id else []})
        except TikTokError as exc:
            flash(f"Không đọc được TikTok để kiểm ID: {exc}")
            return redirect(url_for("job_view", jid=jid))
        if owned.get("campaign_id") != campaign_id or (adgroup_id and owned.get("adgroup_id") != adgroup_id) or (ad_id and ad_id not in (owned.get("ad_ids") or [])):
            flash("ID không thuộc tài khoản này. Chưa ghi nhận.")
            return redirect(url_for("job_view", jid=jid))
        if not store.resolve_launch_claim(version, advertiser_id, campaign_id, owned.get("adgroup_id") or "", (owned.get("ad_ids") or [""])[0]):
            flash("Không ghi nhận được vì claim không còn ở trạng thái trùng dấu.")
            return redirect(url_for("job_view", jid=jid))
        store.audit("resolve-claim", f"{version} {advertiser_id} {campaign_id}", _actor(), request.remote_addr or "")
        flash("Đã ghi nhận ID. Bấm Chạy lại để tạo phần còn thiếu.")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/jobs/<int:jid>/retry")
    @feature_required("bulk")
    def job_retry(jid: int):
        if store.get_setting("launch_halt") == "1":
            flash("Đang dừng khẩn cấp. Quản trị phải bỏ chặn trước khi chạy lại.")
            return redirect(url_for("job_view", jid=jid))
        item_id = request.form.get("item_id")
        refusal = jobs.retry_failed(jid, int(item_id) if item_id else None, confirmed=request.form.get("guard_confirm") == "1")
        if refusal:
            flash(refusal)
            return redirect(url_for("job_view", jid=jid))
        store.audit("retry", str(jid), _actor(), request.remote_addr or "")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/jobs/<int:jid>/run-real")
    @feature_required("bulk")
    def job_run_real(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        if not job.get("dry_run"):
            flash("Chỉ chạy thật từ một lượt kiểm tra trước chưa tạo quảng cáo.")
            return redirect(url_for("job_view", jid=jid))
        if store.get_setting("launch_halt") == "1":
            flash("Đang dừng khẩn cấp. Quản trị phải bỏ chặn trước khi tạo chiến dịch.")
            return redirect(url_for("job_view", jid=jid))
        ready = [item for item in job["items"] if item["status"] == "success"]
        message = guard_account_count(len(ready))
        if message:
            flash(message)
            return redirect(url_for("job_view", jid=jid))
        if not ready:
            flash("Không có tài khoản đạt kiểm tra.")
            return redirect(url_for("job_view", jid=jid))
        import guard as guard_mod

        paired = list(zip(ready, guard_mod.verdicts_for_launch(store, job.get("spec") or {}, ready)))
        ready = [item for item, verdict in paired if verdict.status != "block"]
        refusal = guard_mod.authorize_money_write(
            [verdict for _, verdict in paired if verdict.status != "block"],
            confirmed=request.form.get("guard_confirm") == "1",
            store=store,
        )
        if refusal or not ready:
            if not refusal:
                reasons = [reason for _, verdict in paired if verdict.status == "block" for reason in (verdict.reasons or [])]
                refusal = ("Budget Guard chặn: " + " ".join(reasons)) if reasons else "Budget Guard chặn mọi tài khoản của lượt này."
            flash(refusal)
            return redirect(url_for("job_view", jid=jid))
        try:
            pixels = builder.PixelList(store.list_pixels())
        except Exception:
            flash("Không đọc được danh sách pixel. Đồng bộ lại rồi thử.")
            return redirect(url_for("job_view", jid=jid))
        accounts = {row["advertiser_id"]: row for row in store.list_accounts()}
        kept_ready = []
        pixel_notes = []
        for item in ready:
            account = accounts.get(str(item.get("advertiser_id"))) or {"advertiser_id": item.get("advertiser_id"), "currency": ""}
            overrides = item.get("overrides") or {}
            _pixel, event_error = builder.resolve_pixel_event(
                job.get("spec") or {},
                account,
                pixels,
                str(overrides.get("pixel_id") or ""),
                str(overrides.get("optimization_event") or ""),
            )
            if event_error:
                pixel_notes.append(f"{account.get('name') or item.get('advertiser_id')}: {event_error}")
            else:
                kept_ready.append(item)
        ready = kept_ready
        if pixel_notes and ready:
            flash("Bỏ qua: " + "; ".join(pixel_notes[:8]))
        if not ready:
            flash("; ".join(pixel_notes[:8]) or "Sự kiện tối ưu không thuộc pixel đã chọn.")
            return redirect(url_for("job_view", jid=jid))
        version = store.get_setting(f"job_draft:{jid}") or f"job:{jid}"
        existing = store.get_setting(f"launched:{version}")
        if existing.startswith("pending"):
            flash("Đang tạo thật. Nếu trạng thái bị kẹt, quản trị dùng Gỡ kẹt.")
            return redirect(url_for("job_view", jid=jid))
        if not existing:
            if not store.claim_launch(version):
                flash("Lượt kiểm tra này đã được chạy thật. Không tạo thêm chiến dịch.")
                return redirect(url_for("job_view", jid=jid))
            chosen = ready
            claimed: list[str] = []
        else:
            covered = store.covered_advertisers(version)
            stuck = store.stuck_pending_jobs(version)
            stuck_accounts: set[str] = set()
            resumed = False
            cancelled_stuck = False
            for stuck_id in stuck:
                if store.get_setting(f"job_cancel:{stuck_id}") == "1":
                    cancelled_stuck = True
                    continue
                stuck_job = store.get_job(stuck_id) or {}
                for stuck_item in stuck_job.get("items") or []:
                    if stuck_item["status"] == "pending":
                        stuck_accounts.add(str(stuck_item["advertiser_id"]))
                if jobs.resume_stuck(stuck_id, confirmed=request.form.get("guard_confirm") == "1"):
                    resumed = True
            chosen = [item for item in ready if str(item["advertiser_id"]) not in covered and str(item["advertiser_id"]) not in stuck_accounts]
            claimed = store.claim_accounts(version, [str(item["advertiser_id"]) for item in chosen])
            chosen = [item for item in chosen if str(item["advertiser_id"]) in claimed]
            if not chosen:
                store.release_cancelled_account_locks(version, [str(item["advertiser_id"]) for item in ready])
                chosen = [item for item in ready if str(item["advertiser_id"]) not in covered and str(item["advertiser_id"]) not in stuck_accounts]
                claimed = store.claim_accounts(version, [str(item["advertiser_id"]) for item in chosen])
                chosen = [item for item in chosen if str(item["advertiser_id"]) in claimed]
            if not chosen:
                waiting = False
                for real_id in store.real_job_ids(version):
                    real_job = store.get_job(real_id) or {}
                    if real_job.get("status") in ("queued", "running"):
                        waiting = True
                if not waiting:
                    for item in ready:
                        claim = store.get_launch_claim(version, str(item["advertiser_id"])) or {}
                        left = _seconds_until(str(claim.get("late_until") or ""))
                        if (left and left > 0) or int(claim.get("inflight_job") or 0):
                            waiting = True
                if resumed:
                    flash("Đang chạy lại tài khoản bị kẹt.")
                elif cancelled_stuck:
                    flash("Lượt đã huỷ.")
                elif waiting:
                    flash("Đang chờ request trước đó trên TikTok. Chưa tạo thêm.")
                else:
                    flash("Không còn tài khoản chưa có chiến dịch.")
                return redirect(url_for("job_view", jid=jid))
        try:
            fresh = jobs.enqueue(
                job.get("name") or "Tạo thật",
                job.get("spec") or {},
                [{"advertiser_id": item["advertiser_id"], "bc_id": item.get("bc_id") or "", "overrides": item.get("overrides") or {}} for item in chosen],
                dry_run=False,
                launch_version=version,
            )
        except Exception:
            if not existing:
                store.release_launch(version)
            for advertiser_id in claimed:
                store.release_account(version, advertiser_id)
            raise
        store.complete_launch(version, fresh)
        if not version.startswith("job:"):
            store.delete_wizard_draft(version)
            if session.get("wizard_draft_id") == version:
                session.pop("wizard_draft_id", None)
        return redirect(url_for("job_view", jid=fresh))

    @app.post("/jobs/<int:jid>/unstick")
    @admin_required
    @feature_required("bulk")
    def job_unstick(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        version = store.get_setting(f"job_draft:{jid}") or f"job:{jid}"
        before = len(store.list_jobs())
        changed = store.recover_stuck_launches(90, only_version=version)
        if not changed:
            current = store.get_setting(f"launched:{version}")
            if current.isdigit():
                flash(f"Lượt này đã gắn với job {current}. Không tạo thêm.")
            elif str(current).startswith("pending"):
                flash("Đang tạo, thử lại sau 90 giây.")
            else:
                flash("Không có trạng thái kẹt để gỡ.")
        else:
            flash("Đã gỡ trạng thái kẹt. Không tạo chiến dịch mới.")
        if len(store.list_jobs()) != before:
            flash("Gỡ kẹt không được tạo chiến dịch mới.")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/jobs/launch-halt/clear")
    @admin_required
    def clear_launch_halt():
        store.set_setting("launch_halt", "0")
        store.audit("launch_halt_clear", "admin bỏ chặn tạo chiến dịch", _actor(), request.remote_addr or "")
        jobs.resume_after_halt(confirmed=request.form.get("guard_confirm") == "1")
        flash("Đã bỏ chặn. Lượt đang kẹt sẽ được chạy lại.")
        return redirect(url_for("jobs_list"))

    @app.post("/jobs/<int:jid>/cancel")
    @feature_required("bulk")
    def job_cancel(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        if job["status"] not in ("queued", "running", "stopped"):
            flash("Chỉ huỷ được lượt đang chờ, đang chạy hoặc đã dừng.")
            return redirect(url_for("job_view", jid=jid))
        store.set_setting(f"job_cancel:{jid}", "1")
        version = store.get_setting(f"job_version:{jid}") or store.get_setting(f"job_draft:{jid}") or ""
        store.release_job_claims(version, jid)
        store.update_job_status(jid, "cancelled")
        for item in job["items"]:
            if item["status"] in ("pending", "queued"):
                store.update_item(item["id"], "cancelled", error="Đã huỷ.")
        store.audit("job_cancel", str(jid), _actor(), request.remote_addr or "")
        flash("Đã huỷ lượt chạy. Lượt này sẽ không tự tạo tiếp.")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/jobs/<int:jid>/campaigns/delete")
    @admin_required
    @feature_required("bulk")
    def job_delete_campaign(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        if request.form.get("irreversible") != "1":
            return ("Cần đánh dấu «Tôi hiểu thao tác này không hoàn tác được» trước khi xoá.", 400)
        advertiser_id = (request.form.get("advertiser_id") or "").strip()
        campaign_id = (request.form.get("campaign_id") or "").strip()
        owned = False
        for item in job["items"]:
            created = ((item.get("result") or {}).get("created")) or {}
            if str(item.get("advertiser_id")) == advertiser_id and str(created.get("campaign_id") or "") == campaign_id:
                owned = True
                break
        if not owned or not campaign_id:
            flash("Chỉ xoá chiến dịch do lượt này tạo.")
            return redirect(url_for("job_view", jid=jid))
        try:
            import money_gateway

            api = client()
            money_gateway.send_status(
                api,
                advertiser_id,
                "campaign",
                [campaign_id],
                "DELETE",
                "",
                money_gateway.Intent(
                    store=store,
                    kind="delete",
                    advertiser_id=advertiser_id,
                    level="campaign",
                    object_id=campaign_id,
                    field="operation_status",
                    user_confirmed=True,
                    actor=_actor(),
                    source="campaign_delete",
                    allow_cancelled=True,
                ),
            )
        except money_gateway.MoneyRefused as exc:
            flash(str(exc))
            return redirect(url_for("job_view", jid=jid))
        except TikTokError as exc:
            flash(f"Không xoá được chiến dịch: {exc}")
            return redirect(url_for("job_view", jid=jid))
        note_status_write("campaign", [campaign_id], "DELETE")
        store.audit("campaign_delete", f"{advertiser_id} {campaign_id}", _actor(), request.remote_addr or "")
        flash("Đã gửi lệnh xoá. Danh sách TikTok có thể còn hiện chiến dịch khoảng 1 phút.")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/jobs/<int:jid>/reenable")
    @admin_required
    @feature_required("bulk")
    def job_reenable(jid: int):
        job = store.get_job(jid)
        if not job:
            abort(404)
        if job.get("dry_run"):
            flash("Lượt kiểm tra không có quảng cáo để bật lại.")
            return redirect(url_for("job_view", jid=jid))
        if job.get("status") != "cancelled":
            flash("Chỉ bật lại được lượt đã huỷ.")
            return redirect(url_for("job_view", jid=jid))
        if store.get_setting("launch_halt") == "1":
            flash("Đang dừng khẩn cấp. Không bật lại.")
            return redirect(url_for("job_view", jid=jid))
        from guard import authorize_money_write

        locked = authorize_money_write([], confirmed=True, store=store)
        if locked:
            flash(locked)
            return redirect(url_for("job_view", jid=jid))
        desired = str(((job.get("spec") or {}).get("campaign") or {}).get("operation_status") or "DISABLE").upper()
        if desired != "ENABLE":
            flash("Mẫu chọn tắt, không bật lại.")
            return redirect(url_for("job_view", jid=jid))
        version = store.get_setting(f"job_version:{jid}") or ""
        spec = job.get("spec") or {}
        mode = spec.get("mode") or ""

        if version:
            for item in job["items"]:
                adv = str(item["advertiser_id"])
                claim = store.get_launch_claim(version, adv)
                owner = int((claim or {}).get("job_id") or 0)
                if owner != jid and jobs._owner_is_live(owner):
                    continue
                with jobs.late_lock(version, adv):
                    store.protect_late_reconcile(version, adv)
        api = client()
        errors: list[str] = []
        turned = 0
        saw_group = False
        saw_ad = False
        armed_late = False
        enabled: list[tuple[str, dict]] = []
        id_notes: list[str] = []
        bodies = {
            "mode": mode,
            "campaign": spec.get("campaign") or {"operation_status": desired},
            "adgroup": spec.get("adgroup") or {},
            "ad": spec.get("ad") or {},
        }
        halted_midway = False
        attempted: list[tuple[str, dict]] = []
        for item in job["items"]:
            if store.get_setting("launch_halt") == "1":
                halted_midway = True
                break
            adv = str(item["advertiser_id"])
            created = dict(((item.get("result") or {}).get("created")) or {})
            claim = store.get_launch_claim(version, adv) if version else None
            late = store.get_late_reconcile(version, adv) if version else None
            late_created = dict((late or {}).get("created") or {})
            owner = int((claim or {}).get("job_id") or 0)
            late_owner = int((late or {}).get("job_id") or 0)
            ours = late_owner in (0, jid)
            if owner != jid and jobs._owner_is_live(owner):
                continue
            if late and ours and (int(late.get("arm_enable") or 0) or int(late.get("protect_claim") or 0)):
                armed_late = True
            if owner not in (0, jid):
                created = late_created if ours else {}
            elif claim or late_created:
                created = {
                    "campaign_id": created.get("campaign_id") or (claim or {}).get("campaign_id") or late_created.get("campaign_id") or "",
                    "adgroup_id": created.get("adgroup_id") or (claim or {}).get("adgroup_id") or late_created.get("adgroup_id") or "",
                    "ad_ids": list(
                        created.get("ad_ids")
                        or ([claim["ad_id"]] if claim and claim.get("ad_id") else late_created.get("ad_ids") or [])
                    ),
                }
            if not (created.get("campaign_id") or created.get("adgroup_id") or created.get("ad_ids")):
                continue
            if store.get_setting("launch_halt") == "1":
                halted_midway = True
                break
            locked = authorize_money_write([], confirmed=True, store=store)
            if locked:
                flash(locked)
                break
            attempted.append((adv, created))
            note = jobs.runner._reenable_parents(api, adv, created, bodies)
            if note:
                errors.append(note)
            else:
                turned += 1
                enabled.append((adv, created))
                parts = [f"campaign {created['campaign_id']}"] if created.get("campaign_id") else []
                if created.get("adgroup_id"):
                    saw_group = True
                    parts.append(f"adgroup {created['adgroup_id']}")
                if created.get("ad_ids"):
                    saw_ad = True
                    parts.append("ad " + ",".join(str(item_id) for item_id in created["ad_ids"]))
                if parts:
                    id_notes.append(f"{adv} " + " ".join(parts))
        if version and not (halted_midway or store.get_setting("launch_halt") == "1"):
            still_armed = False
            for item in job["items"]:
                adv = str(item["advertiser_id"])
                late = store.get_late_reconcile(version, adv) or {}
                if int(late.get("job_id") or 0) in (0, jid):
                    store.mark_late_due(version, adv)
            jobs.reconcile_late()
            for item in job["items"]:
                adv = str(item["advertiser_id"])
                late = store.get_late_reconcile(version, adv) or {}
                if int(late.get("job_id") or 0) in (0, jid) and int(late.get("arm_enable") or 0):
                    still_armed = True
                    store.schedule_late_next(version, adv, 1, bump=False)
            if still_armed:
                store.set_setting(f"reenable_state:{jid}", "pending")
            elif turned or armed_late:
                store.set_setting(f"reenable_state:{jid}", "done")
        if halted_midway or store.get_setting("launch_halt") == "1":
            warnings: list[str] = []
            for adv, created in attempted:
                warnings.extend(jobs.runner._disable_all(api, adv, created, mode) or [])
                if version:
                    if not store.get_late_reconcile(version, adv):
                        store.schedule_late_reconcile(version, adv, jid, 0, mode or "manual", bodies, created, False, 30)
                    store.mark_late_due(version, adv)
            detail = f"{jid} dừng khẩn cấp trong lúc bật lại"
            if warnings:
                detail += " " + "; ".join(warnings)
            store.audit("reenable_failed", detail, _actor(), request.remote_addr or "")
            failed = [note for note in errors if "Không tắt" in note]
            failed.extend(warnings)
            if failed:
                flash("Đang dừng khẩn cấp. Chưa tắt được: " + "; ".join(failed))
            else:
                flash("Đang dừng khẩn cấp. Đã tắt lại những gì vừa bật.")
            return redirect(url_for("job_view", jid=jid))
        if errors:
            detail = "; ".join(errors)
            store.audit("reenable_failed", f"{jid} {detail}", _actor(), request.remote_addr or "")
            flash("Không bật lại được: " + detail)
        elif not turned and armed_late:
            enabled_bits: list[str] = []
            if version:
                for item in job["items"]:
                    late = store.get_late_reconcile(version, str(item["advertiser_id"])) or {}
                    created = late.get("created") or {}
                    bits = []
                    if created.get("campaign_id"):
                        bits.append(f"campaign {created['campaign_id']}")
                    if created.get("adgroup_id"):
                        bits.append(f"adgroup {created['adgroup_id']}")
                    ads = [str(ad_id) for ad_id in (created.get("ad_ids") or []) if ad_id]
                    if ads:
                        bits.append("ad " + ",".join(ads))
                    if bits:
                        enabled_bits.append(str(item["advertiser_id"]) + " " + " ".join(bits))
            if enabled_bits and store.get_setting(f"reenable_state:{jid}") == "done":
                store.audit("reenable", f"{jid} bật lại qua đối soát trễ: " + "; ".join(enabled_bits), _actor(), request.remote_addr or "")
            else:
                store.audit("reenable", f"{jid} giao đối soát trễ bật lại", _actor(), request.remote_addr or "")
            flash("Đã giao cho đối soát trễ bật lại các object tới muộn.")
        elif not turned:
            flash("Không có chiến dịch của lượt này để bật lại.")
        else:
            detail = f"{jid} bật lại {turned} tài khoản"
            if id_notes:
                detail += ": " + "; ".join(id_notes)
            store.audit("reenable", detail, _actor(), request.remote_addr or "")
            label = "chiến dịch"
            if saw_group:
                label += ", nhóm"
            if saw_ad:
                label += " và quảng cáo"
            flash(f"Đã bật lại {label}.")
        return redirect(url_for("job_view", jid=jid))

    @app.post("/delete")
    def delete_route():
        kind = request.form.get("kind") or "job"
        raw_id = request.form.get("id") or ""
        if not raw_id.isdigit():
            abort(400)
        if kind == "template":
            if not g.license.allows("templates"):
                abort(403)
            store.delete_template(int(raw_id))
            store.audit("delete_template", raw_id, _actor(), request.remote_addr or "")
            return redirect(url_for("template_edit"))
        store.delete_job(int(raw_id))
        store.audit("delete", raw_id, _actor(), request.remote_addr or "")
        flash("Đã xoá tác vụ.")
        return redirect(url_for("jobs_list"))

    @app.post("/quit")
    @admin_required
    def quit_app():
        _revoke_broker_tokens()
        store.clear_token()
        store.audit("quit", "ngắt kết nối", _actor(), request.remote_addr or "")
        session.pop("selected", None)
        session.pop("wizard_draft_id", None)
        session.pop("wizard_spec", None)
        return redirect(url_for("bye"))

    @app.get("/bye")
    def bye():
        return render("bye.html", message="Đã ngắt kết nối TikTok. Bạn có thể đóng cửa sổ này.")

    def save_config(app_id: str, secret: str, mode: str, confirmed: bool = False) -> bool:
        if release_build() and str(mode or "").strip().lower() == "sandbox":
            flash("TikTok không còn hỗ trợ Sandbox. AdFlow không lưu chế độ này và không gửi request.")
            return False
        mode = normalize_mode(mode, config.mode)
        if app_id:
            store.set_setting("app_id", app_id)
            config.app_id = app_id
        if secret:
            store.set_secret_setting("app_secret", secret)
            config.app_secret = secret
        if mode and mode != config.mode:
            if _cross_mode(config.mode, mode) and not confirmed:
                return False
            if not apply_mode(mode):
                return "busy"
            store.set_setting("preferred_mode", config.mode)
        return True

    def apply_mode(mode: str) -> bool:
        requested = normalize_mode(mode, config.mode)
        if requested == config.mode:
            return True
        reason = jobs.try_begin_mode_switch()
        if reason:
            flash(reason)
            return False
        try:
            apply_config_mode(config, requested)
            if config.mode == "mock":
                ensure_mock(config)
        finally:
            jobs.finish_mode_switch()
        return True

    @app.post("/mode")
    @admin_required
    def switch_mode():
        raw_mode = (request.form.get("mode") or request.form.get("app_mode") or "").strip().lower()
        if release_build() and raw_mode == "sandbox":
            flash("TikTok không còn hỗ trợ Sandbox. AdFlow không chuyển sang Sandbox và không gửi request.")
            return redirect(url_for("settings"))
        requested = normalize_mode(raw_mode, config.mode)
        if request.form.get("cancel") == "1":
            flash("Đã huỷ chuyển chế độ.")
            return redirect(url_for("settings"))
        if _cross_mode(config.mode, requested) and request.form.get("confirm") != "1":
            return render(
                "mode_confirm.html",
                target_mode=requested,
                target_label=_mode_label(requested),
            )
        if not apply_mode(requested):
            return redirect(url_for("settings"))
        store.set_setting("preferred_mode", config.mode)
        flash(f"Đã chuyển chế độ {_mode_label(config.mode)}.")
        target = request.referrer or ""
        from urllib.parse import urlsplit
        referrer_path = urlsplit(target).path.rstrip("/") if target else ""
        if (not target.startswith(request.host_url)) or referrer_path == "/mode":
            target = url_for("settings")
        return redirect(target)

    def _fx_context() -> dict:
        import fx

        row = fx.load_rates(store)
        return {
            "fx_row": row,
            "fx_state": fx.freshness(row),
            "fx_message": fx.freshness_message(row),
            "fx_history": store.list_fx_rates(5),
            "fx_targets": fx.TARGETS,
            "fx_pending": session.get("fx_pending") or {},
            "fx_updated_vn": _vn_clock(row["created_at"]) if row else "",
        }

    def _vn_clock(text: str) -> str:
        import bulkedit

        return bulkedit.vn_text(text) + " (UTC+7)" if text else ""

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            action = request.form.get("action") or ""
            minimum_fields = [key for key in request.form if str(key).startswith("min_")]
            if action == "fx_rates":
                # QL-30: chỉ quản trị viên. Tỷ giá đổi số tiền quy đổi nên coi như cài đặt tiền.
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                import fx

                values = {cur: request.form.get(f"fx_{cur}") for cur in fx.TARGETS}
                confirmed = request.form.get("fx_confirm") == "1"
                saved, fx_errors, odd = fx.save_rates(store, values, _actor(), confirmed=confirmed)
                if fx_errors:
                    for message in fx_errors:
                        flash(message, "error")
                    if odd and not confirmed:
                        session["fx_pending"] = {cur: str(values.get(cur) or "") for cur in fx.TARGETS}
                    return redirect(url_for("settings") + "#fx-rates")
                session.pop("fx_pending", None)
                flash(f"Đã lưu tỷ giá (bản v{saved['version']}). Mẫu đã lưu theo USD giữ nguyên số tiền cho tới khi bạn quy đổi lại.", "success")
                return redirect(url_for("settings") + "#fx-rates")
            if action == "budget_guard":
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                if not g.license.allows("guard"):
                    flash("Gói hiện tại không có tính năng này. Mở trang Giấy phép để nâng cấp.")
                    return redirect(url_for("license_page"))
                import math as _math

                from guard import DEFAULT_MAX, load_guard

                current = load_guard(store)
                updated = {"max_daily": {"campaign": dict(current.max_daily["campaign"]), "adgroup": dict(current.max_daily["adgroup"])}, "zero_factor": current.zero_factor}
                minimums = load_minimums(store)
                try:
                    factor = float(request.form.get("zero_factor") or current.zero_factor)
                except ValueError:
                    flash("Hệ số Budget Guard phải là số.")
                    return redirect(url_for("settings"))
                if not _math.isfinite(factor) or factor <= 0:
                    flash("Hệ số Budget Guard phải là số hữu hạn lớn hơn 0.")
                    return redirect(url_for("settings"))
                updated["zero_factor"] = factor
                for level in ("campaign", "adgroup"):
                    floor_key = "campaign_daily" if level == "campaign" else "adgroup_daily"
                    for currency in ("VND", "USD", "GBP", "EUR"):
                        key = f"guard_{level}_{currency}"
                        if key not in request.form:
                            continue
                        raw = (request.form.get(key) or "").strip()
                        if not raw:
                            continue
                        try:
                            value = float(raw)
                        except ValueError:
                            flash("Trần Budget Guard phải là số.")
                            return redirect(url_for("settings"))
                        if not _math.isfinite(value) or value <= 0:
                            flash("Trần Budget Guard phải là số hữu hạn lớn hơn 0.")
                            return redirect(url_for("settings"))
                        floor = (minimums.get(floor_key) or {}).get(currency)
                        if floor is not None and value < float(floor):
                            flash("Trần Budget Guard phải lớn hơn hoặc bằng mức tối thiểu.")
                            return redirect(url_for("settings"))
                        updated["max_daily"][level][currency] = value
                store.set_setting("budget_guard", json.dumps(updated))
                flash("Đã lưu Budget Guard.")
                return redirect(url_for("settings"))
            if action in ("allow_live_bulk_writes", "live_write"):
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                from guard import live_write_enabled

                chosen = request.form.getlist("allow_live_bulk_writes") + request.form.getlist("allow_live_write")
                enabled = "1" if "1" in chosen else "0"
                if enabled == "1" and request.form.get("confirm") != "1":
                    flash("Bật ghi trên tài khoản thật cần xác nhận.")
                    return redirect(url_for("settings"))
                previous = "1" if live_write_enabled(store) else "0"
                store.set_setting("allow_live_write", enabled)
                store.set_setting("allow_live_bulk_writes", enabled)
                store.audit("live_write", enabled, _actor(), request.remote_addr or "")
                store.log_change(
                    actor=_actor(),
                    source="settings",
                    mode=config.mode,
                    field="allow_live_write",
                    old_value=previous,
                    new_value=enabled,
                    outcome="success",
                )
                flash("Đã bật ghi trên tài khoản thật." if enabled == "1" else "Đã tắt ghi trên tài khoản thật.")
                return redirect(url_for("settings"))
            if action == "minimums" or (not action and minimum_fields):
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                minimums = load_minimums(store)
                for level in ("campaign_daily", "adgroup_daily"):
                    for currency in ("VND", "USD", "GBP", "EUR"):
                        key = f"min_{level}_{currency}"
                        if key in request.form:
                            raw = (request.form.get(key) or "").strip()
                            if not raw:
                                continue
                            try:
                                value = float(raw)
                            except ValueError:
                                flash("Ngưỡng ngân sách phải là số.")
                                return redirect(url_for("settings"))
                            if not math.isfinite(value):
                                flash("Ngưỡng ngân sách phải là số hữu hạn.")
                                return redirect(url_for("settings"))
                            if value < 0:
                                flash("Ngưỡng ngân sách phải lớn hơn hoặc bằng 0.")
                                return redirect(url_for("settings"))
                            from guard import load_guard

                            ceiling = (load_guard(store).max_daily.get("campaign" if level == "campaign_daily" else "adgroup") or {}).get(currency)
                            if ceiling is not None and value > float(ceiling):
                                flash("Mức tối thiểu không được cao hơn trần Budget Guard.")
                                return redirect(url_for("settings"))
                            minimums[level][currency] = value
                store.set_setting("budget_minimums", json.dumps(minimums))
                flash("Đã lưu ngưỡng ngân sách.")
                return redirect(url_for("settings"))
            if action == "oauth_mode":
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                requested = (request.form.get("oauth_mode") or "").strip().lower()
                if requested not in ("byo", "broker"):
                    flash("Cách kết nối không hợp lệ.")
                    return redirect(url_for("settings"))
                if requested == "broker" and not broker_public_key_pem():
                    flash("Kết nối qua AdFlow chưa được bật trên bản này.")
                    return redirect(url_for("settings"))
                if requested == "broker" and not broker_url():
                    flash("Chưa có địa chỉ AdFlow hợp lệ.")
                    return redirect(url_for("settings"))
                if request.form.get("confirm") != "1":
                    pending = ""
                    if g.user:
                        raw_pending = store.get_setting("pending_totp:" + g.user["email"], "")
                        if raw_pending.startswith("enc:"):
                            pending = decrypt(store.token_key, raw_pending[4:])
                    from guard import load_guard

                    return render(
                        "settings.html",
                        settings={
                            "app_id": config.app_id or store.get_setting("app_id"),
                            "has_secret": bool(config.app_secret or store.get_secret_setting("app_secret")),
                            "preferred_mode": store.get_setting("preferred_mode", config.mode),
                        },
                        minimums=load_minimums(store),
                        guard=load_guard(store),
                        data_dir=str(config.data_dir),
                        ready=bool(store.token_meta("sandbox" if config.mode == "sandbox" else "live").get("connected")),
                        app_id=config.app_id or store.get_setting("app_id") or "",
                        redirect_uri=config.redirect_uri,
                        token=store.token_meta("sandbox" if config.mode == "sandbox" else "live"),
                        users=store.list_users() if g.license.allows("roles") else [],
                        pending_totp=pending,
                        otpauth_uri=otpauth_uri(g.user["email"], pending) if pending and g.user else "",
                        totp_qr=qr_svg(otpauth_uri(g.user["email"], pending)) if pending and g.user else "",
                        audit=store.recent_audit(20),
                        **_fx_context(),
                        oauth_mode=_oauth_is_broker() and "broker" or "byo",
                        broker_ready=broker_ready(),
                        oauth_confirm=requested,
                    )
                store.set_setting("oauth_mode", requested)
                store.audit("oauth_mode", requested, _actor(), request.remote_addr or "")
                flash("Đã đổi cách kết nối TikTok.")
                return redirect(url_for("settings"))
            if action == "save":
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                requested_mode = (request.form.get("mode") or config.mode).strip().lower()
                saved = save_config(
                    (request.form.get("app_id") or "").strip(),
                    request.form.get("app_secret") or "",
                    requested_mode,
                    confirmed=request.form.get("confirm") == "1",
                )
                if saved == "busy":
                    return redirect(url_for("settings"))
                if not saved:
                    target = normalize_mode(requested_mode, config.mode)
                    return render(
                        "mode_confirm.html",
                        target_mode=target,
                        target_label=_mode_label(target),
                    )
                if (request.form.get("oauth_mode") or "").strip().lower() == "byo":
                    store.set_setting("oauth_mode", "byo")
                    store.audit("oauth_mode", "byo", _actor(), request.remote_addr or "")
                flash("Đã lưu cấu hình.")
                if request.form.get("next") == "onboarding":
                    return redirect(url_for("onboarding", step="connect"))
            elif action == "password":
                user = g.user
                if not user or not verify_password(request.form.get("old_password") or "", user["password_hash"]):
                    flash("Mật khẩu hiện tại không đúng.")
                else:
                    new_password = request.form.get("new_password") or ""
                    from rcflow import password_problem

                    problem = password_problem(new_password, new_password, user["email"])
                    if problem:
                        flash(problem)
                    else:
                        store.upsert_user(user["email"], hash_password(new_password), user["role"])
                        session["auth_epoch"] = store.bump_session_epoch(user["email"])
                        session["user_id"] = user["id"]
                        flash("Đã đổi mật khẩu. Các phiên đăng nhập khác đã bị đăng xuất.")
            elif action == "totp":
                user = g.user
                pending_key = "pending_totp:" + user["email"]
                if request.form.get("enable") == "1":
                    secret = new_totp_secret()
                    store.set_setting(pending_key, "enc:" + encrypt(store.token_key, secret))
                    flash("Quét mã rồi nhập OTP để bật 2FA.")
                elif request.form.get("confirm") == "1":
                    raw = store.get_setting(pending_key, "")
                    secret = decrypt(store.token_key, raw[4:]) if raw.startswith("enc:") else ""
                    if secret and totp_verify(secret, request.form.get("code") or ""):
                        store.set_totp(user["email"], secret)
                        store.set_setting(pending_key, "")
                        flash("Đã bật 2FA.")
                    else:
                        flash("OTP chưa đúng.")
                else:
                    password_ok = verify_password(request.form.get("password") or "", user["password_hash"])
                    otp_ok = bool(user.get("totp_secret")) and totp_verify(user["totp_secret"], request.form.get("code") or "")
                    if not password_ok and not otp_ok:
                        flash("Cần mật khẩu hoặc OTP hiện tại để tắt 2FA.")
                    else:
                        store.set_totp(user["email"], None)
                        flash("Đã tắt 2FA.")
            elif action == "user":
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                if not g.license.allows("roles"):
                    flash("Gói hiện tại không có nhiều người dùng.")
                else:
                    email = (request.form.get("email") or "").strip().lower()
                    role = request.form.get("role") or "staff"
                    password = request.form.get("password") or ""
                    from rcflow import password_problem

                    problem = password_problem(password, password, email)
                    if role not in ("admin", "staff", "approver") or "@" not in email or problem:
                        flash(problem or "Email, vai trò hoặc mật khẩu không hợp lệ.")
                    else:
                        store.upsert_user(email, hash_password(password), role)
                        epoch = store.bump_session_epoch(email)
                        if g.user and g.user["email"] == email:
                            session["auth_epoch"] = epoch
                        store.audit("user_upsert", email, _actor(), request.remote_addr or "")
                        flash("Đã lưu người dùng.")
            return redirect(url_for("settings"))
        pending = ""
        if g.user:
            raw_pending = store.get_setting("pending_totp:" + g.user["email"], "")
            if raw_pending.startswith("enc:"):
                pending = decrypt(store.token_key, raw_pending[4:])
        minimums = load_minimums(store)
        from guard import load_guard

        guard_config = load_guard(store)
        from guard import live_write_enabled

        meta = store.token_meta("sandbox" if config.mode == "sandbox" else "live")
        mode_name = "broker" if _oauth_is_broker() else "byo"
        return render(
            "settings.html",
            settings={
                "app_id": config.app_id or store.get_setting("app_id"),
                "has_secret": bool(config.app_secret or store.get_secret_setting("app_secret")),
                "preferred_mode": store.get_setting("preferred_mode", config.mode),
            },
            minimums=minimums,
            guard=guard_config,
            allow_live_bulk_writes=live_write_enabled(store),
            live_write_enabled=live_write_enabled(store),
            connection={
                "id": 1,
                "connected": bool(meta.get("connected")),
                "account_count": len(store.list_accounts()),
                "connected_at": "",
                "oauth_mode": mode_name,
            },
            data_dir=str(config.data_dir),
            ready=bool(meta.get("connected")),
            app_id=config.app_id or store.get_setting("app_id") or "",
            redirect_uri=config.redirect_uri,
            token=store.token_meta("sandbox" if config.mode == "sandbox" else "live"),
            users=store.list_users() if g.license.allows("roles") else [],
            pending_totp=pending,
            otpauth_uri=otpauth_uri(g.user["email"], pending) if pending and g.user else "",
            totp_qr=qr_svg(otpauth_uri(g.user["email"], pending)) if pending and g.user else "",
            audit=store.recent_audit(20),
            **_fx_context(),
            oauth_mode=mode_name,
            broker_ready=broker_ready(),
            oauth_confirm="",
        )

    @app.route("/campaigns")
    @feature_required("bulk_edit")
    def campaigns_manage():
        import bulkedit

        import readjob

        job_id = str(request.args.get("job") or "").strip()
        level_arg = request.args.get("level") if request.args.get("level") in ("campaign", "adgroup") else "campaign"

        def start_background(accounts):
            # Chỉ chạy nền khi trang chưa đang theo dõi một lượt đọc (tránh vòng lặp mở lại).
            if job_id:
                return ""
            return readjob.start(store, client(), accounts, level=level_arg, actor=_actor(), include_inactive=True)

        try:
            context = bulkedit.campaigns_context(store, client(), request.args, start_background=start_background)
        except TikTokError as exc:
            context = bulkedit.campaigns_context(store, None, {})
            context["load_error"] = redact(str(exc))
            context["rows"] = []
        if context.get("auto_job"):
            job_id = context["auto_job"]  # trang hiện ngay, khung tiến độ tự tải lại khi đọc xong
        if job_id:
            job = store.get_read_job(job_id)
            if job:
                context["read_job"] = readjob.summary(job)
                if job.get("state") != "running":
                    failed = context["read_job"].get("failed") or []
                    known = {item["advertiser_id"] for item in context.get("stale_accounts") or []}
                    meta = store.account_sync_meta(context.get("level") or "campaign")
                    for item in failed:
                        if item["advertiser_id"] not in known:
                            context.setdefault("stale_accounts", []).append(
                                {**item, "synced_at": bulkedit.vn_text((meta.get(item["advertiser_id"]) or {}).get("synced_at") or "")}
                            )
        return render("campaigns_manage.html", **context)

    def _campaign_scope(form) -> tuple[list[dict], bool]:
        """Tài khoản theo đúng bộ lọc đang xem (QL-31: không đọc lại tất cả khi chỉ lọc 1 TK)."""
        import accstatus

        accounts = store.list_accounts()
        adv = str(form.get("advertiser_id") or "").strip()
        bc = str(form.get("bc_id") or "").strip()
        group = accstatus.valid_filter(form.get("acc_status"))
        picked = {str(item) for item in form.getlist("accounts") if str(item)} if hasattr(form, "getlist") else set()
        if picked:
            accounts = [row for row in accounts if str(row["advertiser_id"]) in picked]
        if adv:
            accounts = [row for row in accounts if str(row["advertiser_id"]) == adv]
        if bc:
            accounts = [row for row in accounts if bc in (row.get("bc_ids") or []) or str(row.get("bc_id") or "") == bc]
        if group:
            accounts = [row for row in accounts if accstatus.group(row.get("status")) == group]
        include_inactive = str(form.get("include_inactive") or "") == "1" or bool(adv) or bool(picked)
        return accounts, include_inactive

    @app.post("/campaigns/refresh")
    @feature_required("bulk_edit")
    def campaigns_refresh():
        import readjob

        accounts, include_inactive = _campaign_scope(request.form)
        level = request.form.get("level") if request.form.get("level") in ("campaign", "adgroup") else "campaign"
        try:
            api = client()
        except TikTokError as exc:
            if request.headers.get("Accept", "").startswith("application/json"):
                return jsonify({"ok": False, "error": redact(str(exc))}), 400
            flash(redact(str(exc)), "error")
            return redirect(url_for("campaigns_manage", level=level))
        job_id = readjob.start(store, api, accounts, level=level, actor=_actor(), include_inactive=include_inactive)
        if request.headers.get("Accept", "").startswith("application/json"):
            return jsonify({"ok": True, "job_id": job_id, "status_url": url_for("campaigns_refresh_status", job_id=job_id)})
        keep = {key: request.form.get(key) for key in ("advertiser_id", "bc_id", "status", "q", "acc_status") if request.form.get(key)}
        return redirect(url_for("campaigns_manage", level=level, job=job_id, **keep))

    @app.get("/campaigns/refresh/<job_id>")
    @feature_required("bulk_edit")
    def campaigns_refresh_status(job_id: str):
        import readjob

        job = store.get_read_job(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Không thấy lượt đọc này."}), 404
        data = readjob.summary(job)
        data["ok"] = True
        return jsonify(data)

    @app.post("/campaigns/refresh/<job_id>/cancel")
    @feature_required("bulk_edit")
    def campaigns_refresh_cancel(job_id: str):
        import readjob

        readjob.cancel(job_id)
        if request.headers.get("Accept", "").startswith("application/json"):
            return jsonify({"ok": True})
        return redirect(url_for("campaigns_manage", job=job_id))

    @app.post("/accounts/status-refresh")
    @feature_required("bulk_edit")
    def accounts_status_refresh():
        import readjob

        level = request.form.get("level") if request.form.get("level") in ("campaign", "adgroup") else "campaign"
        try:
            result = readjob.refresh_status(store, client())
        except TikTokError as exc:
            flash(redact(str(exc)), "error")
            return redirect(url_for("campaigns_manage", level=level))
        store.audit("account_status_refresh", f"{result['updated']} TK, {result['failed']} lỗi", _actor(), request.remote_addr or "")
        if result["failed"]:
            flash(f"Đã cập nhật {result['updated']} tài khoản. {result['failed']} tài khoản không đọc được, giữ trạng thái cũ.", "warning")
        else:
            flash(f"Đã cập nhật trạng thái {result['updated']} tài khoản.", "success")
        return redirect(url_for("campaigns_manage", level=level))

    # ---------------- QL-28: sự kiện theo pixel ----------------
    @app.get("/api/pixels/<adv>/<pixel_id>/events")
    @feature_required("wizard")
    def pixel_events_api(adv: str, pixel_id: str):
        import pixelevents

        owned = {str(item.get("pixel_id")) for item in builder.pixels_for_account(store.list_pixels(), adv)}
        if str(pixel_id) not in owned:
            return jsonify({"ok": False, "error": "Pixel không thuộc tài khoản này. Đồng bộ lại tài khoản."}), 404
        try:
            data = pixelevents.load(store, client(), adv, pixel_id, refresh=request.args.get("refresh") == "1")
        except TikTokError as exc:
            return jsonify({"ok": False, "error": redact(str(exc))}), 502
        data = pixelevents.annotate(data, request.args.get("objective") or "", request.args.get("goal") or "")
        data["ok"] = True
        data["note"] = "Trạng thái sự kiện tiêu chuẩn suy ra từ số lần bắn 30 ngày qua API; Ads Manager dùng 90 ngày nên đôi khi khác."
        return jsonify(data)

    @app.get("/api/music")
    @feature_required("wizard")
    def music_api():
        accounts = store.list_accounts()
        adv = str(request.args.get("adv") or (accounts[0]["advertiser_id"] if accounts else ""))
        if not adv:
            return jsonify({"ok": False, "error": "Chưa có tài khoản quảng cáo."}), 400
        keyword = str(request.args.get("q") or "").strip()[:100]
        # TikTok bắt buộc search_type với CAROUSEL_ADS. Có từ khoá thì tìm theo từ khoá; không thì gộp
        # nhạc đã thích + nhạc dùng gần đây (nhạc hệ thống, dùng được cho mọi tài khoản). Không lấy nhạc
        # tự tải lên (SOURCE=USER) vì music_id đó chỉ thuộc một tài khoản, chạy hàng loạt sang TK khác sẽ lỗi.
        if keyword:
            queries = [("SEARCH_BY_KEYWORD", {"keyword": keyword})]
        else:
            queries = [("SEARCH_BY_LIKED", {}), ("SEARCH_BY_HISTORY", {})]
        api = client()
        musics, seen, errors = [], set(), []
        for search_type, extra in queries:
            try:
                data = api.music_list(adv, search_type, **extra) or {}
            except TikTokError as exc:
                errors.append(redact(str(exc)))
                continue
            for row in data.get("musics") or data.get("list") or []:
                music_id = str(row.get("music_id") or "")
                if not music_id or music_id in seen:
                    continue
                seen.add(music_id)
                name = row.get("file_name") or row.get("name") or music_id
                if row.get("author"):
                    name = f"{name} — {row['author']}"
                src = row.get("sources")
                user_upload = "USER" in (src if isinstance(src, list) else [src])
                if user_upload:
                    # Nhạc tự tải lên chỉ thuộc tài khoản đó; chạy hàng loạt sang TK khác TikTok sẽ từ chối.
                    name = f"{name} (nhạc tải lên — chỉ dùng được ở TK đã tải)"
                musics.append({"music_id": music_id, "file_name": name, "duration": row.get("duration"), "user_upload": user_upload})
        musics.sort(key=lambda m: m["user_upload"])
        if errors and len(errors) == len(queries):
            return jsonify({"ok": False, "error": errors[0]}), 502
        return jsonify({"ok": True, "musics": musics})

    # ---------------- Tracking đơn affiliate ----------------
    def _tracking_base() -> str:
        """Rỗng khi tính năng tắt hoặc người xem không phải admin."""
        return track_url() if (getattr(g, "user", None) or {}).get("role") == "admin" else ""

    @app.get("/tracking")
    @admin_required
    def tracking_page():
        import tracking

        base = track_url() or abort(404)
        try:
            data, error = tracking.overview(store, base), ""
        except BrokerError as exc:
            data, error = None, str(exc)
        return render("tracking.html", data=data, tracking_error=error)

    @app.post("/tracking")
    @admin_required
    def tracking_action():
        import tracking

        base = track_url() or abort(404)
        form = request.form
        action = form.get("action", "")
        calls = {
            "link": ("/v1/links/create", {"name": form.get("name", ""), "target_url": form.get("target_url", "")}, "Đã tạo link."),
            "toggle": ("/v1/links/toggle", {"slug": form.get("slug", ""), "active": form.get("active") == "1"}, "Đã đổi trạng thái link."),
            "pixel": ("/v1/pixel", {"pixel_code": form.get("pixel_code", ""), "token": form.get("token", "")}, "Đã lưu pixel. Đơn mới sẽ được gửi về TikTok."),
            "rotate": ("/v1/postback/rotate", {}, "Đã đổi URL postback. Nhớ dán URL mới vào network."),
        }
        path, body, done = calls.get(action) or abort(404)
        try:
            tracking.call(store, base, path, **body)
        except BrokerError as exc:
            flash(str(exc), "error")
        else:
            store.audit(f"tracking_{action}", str(body.get("name") or body.get("slug") or body.get("pixel_code") or ""), _actor(), request.remote_addr or "")
            flash(done, "success")
        return redirect(url_for("tracking_page"))

    # ---------------- QL-29: Báo cáo ----------------
    def _report_scope(args) -> tuple[list[dict], dict, list[dict]]:
        import accstatus
        import readjob

        filters = {
            "advertiser_id": str(args.get("advertiser_id") or "").strip(),
            "bc_id": str(args.get("bc_id") or "").strip(),
            "acc_status": accstatus.valid_filter(args.get("acc_status")),
            "q": str(args.get("q") or "").strip(),
            "include_inactive": str(args.get("include_inactive") or "") == "1",
        }
        accounts = store.list_accounts()
        if filters["advertiser_id"]:
            accounts = [row for row in accounts if str(row["advertiser_id"]) == filters["advertiser_id"]]
        if filters["bc_id"]:
            accounts = [row for row in accounts if filters["bc_id"] in (row.get("bc_ids") or []) or str(row.get("bc_id") or "") == filters["bc_id"]]
        if filters["acc_status"]:
            accounts = [row for row in accounts if accstatus.group(row.get("status")) == filters["acc_status"]]
        chosen, skipped = readjob.plan_accounts(accounts, include_inactive=filters["include_inactive"] or bool(filters["advertiser_id"]))
        return chosen, filters, skipped

    def _report_data(args, *, run: bool):
        import reports

        level = args.get("level") if args.get("level") in reports.LEVELS else "campaign"
        columns = reports.load_columns(store, _actor(), level)
        start, end, preset = reports.resolve_range(args.get("preset") or "7d", args.get("start") or "", args.get("end") or "")
        accounts, filters, skipped = _report_scope(args)
        data = None
        if accounts and run:
            data = reports.fetch(store, client(), accounts, level, start, end, columns, refresh=args.get("refresh") == "1")
        elif accounts:
            key = reports._cache_key(level, sorted(str(a["advertiser_id"]) for a in accounts), start, end, reports._metric_list(level, columns))
            hit = store.get_report_cache(key)
            if hit:
                data = hit["payload"]
                data["cached"] = True
                data["fetched_at"] = hit["fetched_at"]
        rows = reports.filter_rows((data or {}).get("rows") or [], filters["q"])
        g.tracking_error = ""
        if rows and level != "ad" and _tracking_base():
            import fx
            import tracking

            try:
                tracking.attach(rows, tracking.report(store, _tracking_base(), level, start, end), fx.load_rates(store))
                at = columns.index("spend") + 1 if "spend" in columns else 0
                columns = columns[:at] + list(reports.TRACK_METRICS) + columns[at:]
            except BrokerError as exc:
                g.tracking_error = str(exc)
        return level, columns, start, end, preset, accounts, filters, skipped, data, rows

    @app.get("/reports")
    @feature_required("reports")
    def reports_page():
        import bulkedit
        import reports

        error = ""
        try:
            level, columns, start, end, preset, accounts, filters, skipped, data, rows = _report_data(
                request.args, run=request.args.get("run") == "1" or request.args.get("refresh") == "1"
            )
        except (reports.ReportError, TikTokError) as exc:
            error = redact(str(exc))
            level = request.args.get("level") if request.args.get("level") in reports.LEVELS else "campaign"
            columns = reports.load_columns(store, _actor(), level)
            start = end = ""
            preset = request.args.get("preset") or "7d"
            accounts, filters, skipped = _report_scope(request.args)
            data, rows = None, []
        keep = {key: value for key, value in request.args.items() if key in ("level", "preset", "start", "end", "advertiser_id", "bc_id", "acc_status", "q", "include_inactive") and value}
        return render(
            "reports.html",
            level=level,
            levels=reports.LEVELS,
            columns=columns,
            metrics=reports.ALL_METRICS,
            tracking_error=g.get("tracking_error", ""),
            all_columns=list(reports.METRICS),
            presets=reports.PRESETS,
            preset=preset,
            start=start,
            end=end,
            report=data,
            rows=rows,
            totals=reports.totals_by_currency(rows, columns) if rows else [],
            fmt=reports.fmt_value,
            report_error=error,
            filters=filters,
            all_accounts=store.list_accounts(),
            business_centers=store.list_bcs(),
            scope_count=len(accounts),
            skipped_count=len(skipped),
            fetched_vn=bulkedit.vn_text((data or {}).get("fetched_at") or "") if data else "",
            keep=keep,
        )

    @app.get("/reports/export")
    @feature_required("reports")
    def reports_export():
        import reports

        fmt = request.args.get("fmt") if request.args.get("fmt") in ("csv", "xlsx") else "csv"
        try:
            level, columns, start, end, preset, accounts, filters, skipped, data, rows = _report_data(request.args, run=False)
        except (reports.ReportError, TikTokError) as exc:
            flash(redact(str(exc)), "error")
            return redirect(url_for("reports_page"))
        if data is None:
            flash("Chưa có dữ liệu để xuất. Bấm «Đọc báo cáo» trước.", "warning")
            return redirect(url_for("reports_page", **{k: v for k, v in request.args.items() if k != "fmt"}))
        name = f"bao-cao-{level}-{start}-{end}"
        store.audit("report_export", f"{fmt} {level} {start}..{end} {len(rows)} dòng", _actor(), request.remote_addr or "")
        if fmt == "xlsx":
            body = reports.to_xlsx(rows, columns, level, sheet_title=reports.LEVELS[level]["label"])
            return send_file(io.BytesIO(body), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", as_attachment=True, download_name=name + ".xlsx")
        body = reports.to_csv(rows, columns, level, csv_cell)
        return send_file(io.BytesIO(body), mimetype="text/csv", as_attachment=True, download_name=name + ".csv")

    @app.post("/reports/columns")
    @feature_required("reports")
    def reports_columns():
        import reports

        level = request.form.get("level") if request.form.get("level") in reports.LEVELS else "campaign"
        if request.form.get("reset") == "1":
            reports.save_columns(store, _actor(), level, reports.DEFAULT_COLUMNS)
        else:
            reports.save_columns(store, _actor(), level, request.form.getlist("columns"))
        keep = {key: value for key, value in request.form.items() if key in ("preset", "start", "end", "advertiser_id", "bc_id", "acc_status", "q", "include_inactive") and value}
        return redirect(url_for("reports_page", level=level, **keep))

    @app.post("/campaigns/bulk/preview")
    @feature_required("bulk_edit")
    def bulk_edit_preview():
        import bulkedit

        context, status = bulkedit.build_preview(store, client(), request.form, _actor())
        return render("bulk_edit_preview.html", **context), status

    @app.post("/campaigns/bulk/execute")
    @feature_required("bulk_edit")
    def bulk_edit_execute():
        import bulkedit

        kind, payload, status = bulkedit.execute_plan(store, client(), request.form, _actor())
        if kind == "redirect":
            return redirect(url_for("bulk_edit_result", plan_id=payload["plan_id"]))
        return render("bulk_edit_preview.html", **payload), status

    @app.get("/campaigns/bulk/result/<plan_id>")
    @feature_required("bulk_edit")
    def bulk_edit_result(plan_id: str):
        import bulkedit

        context, status = bulkedit.result_context(store, plan_id)
        return render("bulk_edit_result.html", **context), status

    @app.post("/campaigns/bulk/retry")
    @feature_required("bulk_edit")
    def bulk_edit_retry():
        import bulkedit

        context, status = bulkedit.retry_preview(store, client(), request.form, _actor())
        return render("bulk_edit_preview.html", **context), status

    @app.route("/changes")
    @feature_required("log")
    @admin_required
    def changes_page():
        filters = {
            "advertiser_id": (request.args.get("advertiser_id") or "").strip(),
            "outcome": (request.args.get("outcome") or "").strip(),
            "date_from": (request.args.get("date_from") or "").strip(),
            "date_to": (request.args.get("date_to") or "").strip(),
        }
        if request.args.get("export") == "csv":
            import csv as _csv
            import io as _io

            buffer = _io.StringIO()
            writer = _csv.writer(buffer)
            writer.writerow(["created_at", "advertiser_id", "field", "old_value", "new_value", "outcome", "guard_status", "guard_reasons", "request_id", "tiktok_code", "tiktok_message"])
            for row in store.list_changes(filters, limit=20000, offset=0):
                writer.writerow([
                    csv_cell(row.get("created_at")),
                    csv_cell(row.get("advertiser_id")),
                    csv_cell(row.get("field")),
                    csv_cell(row.get("old_value")),
                    csv_cell(row.get("new_value")),
                    csv_cell(row.get("outcome")),
                    csv_cell(row.get("guard_status")),
                    csv_cell(row.get("guard_reasons")),
                    csv_cell(row.get("request_id")),
                    csv_cell(row.get("tiktok_code")),
                    csv_cell(row.get("tiktok_message")),
                ])
            response = make_response(buffer.getvalue())
            response.headers["Content-Type"] = "text/csv; charset=utf-8"
            response.headers["Content-Disposition"] = "attachment; filename=change_log.csv"
            return response
        try:
            page = max(1, int(request.args.get("page") or 1))
        except ValueError:
            page = 1
        rows = store.list_changes(filters, limit=50, offset=(page - 1) * 50)
        return render("changes.html", rows=rows, filters=filters, page=page)

    @app.route("/sandbox/token", methods=["GET", "POST"])
    @admin_required
    def sandbox_token():
        if release_build() or config.mode != "sandbox":
            if release_build():
                flash("TikTok không còn hỗ trợ Sandbox.")
            else:
                flash("Chỉ dán token khi chế độ đang là Sandbox.")
            return redirect(url_for("settings"))
        if request.method == "POST":
            token = (request.form.get("access_token") or "").strip()
            raw_ids = request.form.get("advertiser_ids") or ""
            ids = _split_ids(raw_ids)
            if not token or not ids:
                flash("Cần access token và ít nhất một advertiser ID.")
                return render("sandbox_token.html", advertiser_ids=raw_ids), 400
            store.save_token(token, ids, "sandbox")
            store.audit("sandbox_token", "đã lưu token sandbox mã hoá", _actor(), request.remote_addr or "")
            try:
                sync_from_tiktok()
            except Exception as exc:
                detail = _safe_detail(exc, token)
                _log.error("sandbox sync failed: %s", detail)
                flash(f"Đã lưu token, đồng bộ thất bại: {detail or 'lỗi không xác định'}")
                return redirect(url_for("index"))
            flash("Đã lưu token Sandbox.")
            return redirect(url_for("index"))
        return render("sandbox_token.html", advertiser_ids="")

    def _oauth_is_broker() -> bool:
        return effective_oauth_mode(store.get_setting("oauth_mode", "")) == "broker"

    def _revoke_broker_tokens(*modes: str) -> None:
        if not _oauth_is_broker():
            return
        base = broker_url()
        if not base:
            flash("Đã xoá kết nối trên máy này. Thu hồi token phía TikTok chưa thành công.")
            return
        warned = False
        for slot in modes or ("live", "sandbox"):
            token = store.read_token(slot)
            if not token:
                continue
            try:
                broker_revoke(
                    base,
                    {
                        "license": store.read_license_token(),
                        "installation_id": store.installation_id(),
                        "access_token": token,
                    },
                )
            except BrokerError:
                if not warned:
                    flash("Đã xoá kết nối trên máy này. Thu hồi token phía TikTok chưa thành công.")
                    warned = True

    def _broker_screen(connect: dict, status: int = 200):
        store.set_setting(
            "connect_result",
            json.dumps(
                {
                    "state": connect.get("state") or "idle",
                    "error_code": connect.get("error_code") or "",
                    "request_id": connect.get("request_id") or "",
                    "retry_after": int(connect.get("retry_after") or 300),
                    "account_count": int(connect.get("account_count") or 0),
                    "at": round(time.time(), 3),
                },
                ensure_ascii=False,
            ),
        )
        active = not (onboarding_state_done())
        page = render(
            "broker_finish.html",
            connect=connect,
            onboarding_active=active,
            # Trang này thường mở trong trình duyệt ngoài (bản desktop): ở đó chưa đăng nhập app.
            # Không đưa nút vào app, chỉ bảo quay lại cửa sổ AdFlow (lỗi thật 28/11: khách đăng nhập app trong Chrome).
            external_browser=g.get("user") is None,
        )
        response = app.make_response(page)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def onboarding_state_done() -> bool:
        return bool(store.get_setting("onboarding_completed_at"))

    def _broker_error(error_code: str, request_id: str = "", status: int = 400):
        return _broker_screen(
            {
                "state": "error",
                "error_code": error_code,
                "request_id": request_id,
                "retry_after": 300,
                "accounts": [],
                "account_count": 0,
            },
            status,
        )

    def _broker_finish_values(token_r: str, signature: str, nonce: str):
        if not token_r or not signature or not nonce:
            return _broker_error("verify_failed")
        pem = broker_public_key_pem()
        if not pem:
            return _broker_error("verify_failed")
        if not signature_ok(token_r, signature, nonce, pem):
            return _broker_error("verify_failed")
        priv_b64 = store.consume_broker_session(nonce)
        if not priv_b64:
            return _broker_error("state_expired")
        try:
            data = open_sealed(token_r, signature, nonce, pem, base64.b64decode(priv_b64), store.installation_id())
        except BrokerError as exc:
            code = "verify_failed" if exc.code in {"install", "signature", "decrypt", "broker"} else "tiktok_error"
            return _broker_error(code)
        except ValueError:
            return _broker_error("verify_failed")
        saved = str(data.get("access_token") or "")
        if not saved:
            return _broker_error("tiktok_error")
        store.save_token(saved, list(data.get("advertiser_ids") or []), data.get("scope"))
        store.audit("oauth", "broker", _actor(), request.remote_addr or "")
        if config.mode == "live" or env("ADFLOW_BG_SYNC", "") == "1":
            # Lỗi thật 28/11: đồng bộ BC + 115 TKQC + pixel/danh tính mất ~40 giây ngay trong request này,
            # trình duyệt đứng trắng và khách bấm kết nối lại nhiều lần. Giờ đồng bộ chạy nền.
            _start_catalog_sync(saved)
            granted = len(data.get("advertiser_ids") or [])
            flash("Đã kết nối TikTok. AdFlow đang đồng bộ tài khoản quảng cáo ở chế độ nền.")
            return _broker_screen({"state": "success", "accounts": [], "account_count": granted, "syncing": True, "retry_after": 300})
        try:
            warnings = sync_from_tiktok() or []
        except Exception as exc:
            detail = _safe_detail(exc, saved)
            _log.error("oauth sync failed: %s", detail)
            flash("Đồng bộ sau OAuth thất bại: " + (detail or "lỗi không xác định"))
        else:
            if warnings:
                flash(_redact_secrets(" ".join(warnings), saved))
        accounts = [
            {"advertiser_id": row.get("advertiser_id") or "", "name": row.get("name") or ""}
            for row in store.list_accounts()
        ]
        flash("Đã kết nối TikTok.")
        return _broker_screen({"state": "success", "accounts": accounts, "account_count": len(accounts), "retry_after": 300})

    def catalog_sync_state() -> dict:
        try:
            data = json.loads(store.get_setting("catalog_sync") or "{}")
        except ValueError:
            data = {}
        if data.get("state") == "running" and time.time() - float(data.get("at") or 0) > 1800:
            data = {"state": "error", "error": "Đồng bộ nền bị ngắt (app đã tắt?). Bấm Làm mới tất cả."}
        return data if isinstance(data, dict) else {}

    def _start_catalog_sync(token: str) -> None:
        store.set_setting("catalog_sync", json.dumps({"state": "running", "at": time.time()}))
        actor = _actor()
        addr = request.remote_addr or ""

        def work() -> None:
            started = time.time()
            with app.test_request_context(environ_base={"REMOTE_ADDR": addr}):
                g.user = None
                try:
                    warnings = sync_from_tiktok() or []
                    result = {
                        "state": "done",
                        "at": time.time(),
                        "seconds": round(time.time() - started, 1),
                        "count": len(store.list_accounts()),
                        "warning": _redact_secrets(" ".join(warnings), token)[:500],
                    }
                except Exception as exc:  # luồng nền không được làm sập app
                    detail = _safe_detail(exc, token)
                    _log.error("oauth sync failed: %s", detail)
                    result = {"state": "error", "at": time.time(), "error": detail or "lỗi không xác định"}
            store.set_setting("catalog_sync", json.dumps(result, ensure_ascii=False))
            _log.info("đồng bộ sau kết nối: %s sau %.1fs (%s)", result["state"], time.time() - started, actor)

        threading.Thread(target=work, name="adflow-catalog-sync", daemon=True).start()

    app.extensions["adflow"]["catalog_sync_state"] = catalog_sync_state

    @app.get("/api/catalog-sync")
    def catalog_sync_api():
        response = jsonify({"ok": True, **{k: v for k, v in catalog_sync_state().items() if k in ("state", "count", "error", "warning")}})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/auth")
    @app.get("/login/tiktok")
    @feature_required("oauth")
    def auth_start():
        if _oauth_is_broker():
            return _auth_start_broker()
        if config.mode == "sandbox":
            flash("Sandbox không đổi token bằng OAuth. Dán access token tạo ở developer portal.")
            return redirect(url_for("sandbox_token"))
        app_id, _secret = app_credentials()
        if not app_id:
            flash("Nhập App ID trong Cài đặt trước khi kết nối.")
            return redirect(url_for("settings"))
        try:
            assert_safe_redirect(config.redirect_uri)
        except ValueError:
            return redirect(url_for("auth_error", code="redirect"))
        state = secrets.token_urlsafe(24)
        store.put_state(state)
        session["oauth_state"] = state
        api = TikTokAPI(config.api_base)
        return redirect(api.auth_url(config.auth_base, app_id, config.redirect_uri, state))

    @app.post("/api/desktop/auth-url")
    @feature_required("oauth")
    def desktop_auth_url():
        """Bản desktop: lấy link đăng nhập TikTok để mở bằng trình duyệt của máy.

        Trình duyệt ngoài không có phiên AdFlow, nhưng /broker/finish không cần phiên
        (đối chiếu nonce đã lưu), nên chỉ bước tạo link phải chạy trong cửa sổ app.
        Kết nối không qua AdFlow (BYO/sandbox) cần cookie phiên → ở lại trong cửa sổ.
        """
        if not _oauth_is_broker():
            return jsonify({"ok": False, "navigate": url_for("auth_start")})
        response = _auth_start_broker()
        location = str(response.headers.get("Location") or "")
        if location.startswith("https://"):
            return jsonify({"ok": True, "url": location})
        return jsonify({"ok": False, "navigate": location or url_for("settings")})

    @app.get("/api/desktop/connect-status")
    def desktop_connect_status():
        """Kết quả kết nối gần nhất. Cửa sổ desktop so «at» để biết trình duyệt ngoài đã xong."""
        try:
            data = json.loads(store.get_setting("connect_result") or "{}")
        except ValueError:
            data = {}
        response = jsonify(
            {
                "ok": True,
                "state": str(data.get("state") or "idle"),
                "at": float(data.get("at") or 0),
                "account_count": int(data.get("account_count") or 0),
            }
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    def _auth_start_broker():
        result = license_state()
        iid = store.installation_id()
        if not result.valid or not result.allows("oauth"):
            flash("Cần giấy phép còn hạn, có quyền kết nối, trước khi kết nối qua AdFlow.")
            return redirect(url_for("license_page"))
        if not result.installation_id or result.installation_id != iid:
            flash("Giấy phép chưa gắn với máy này.")
            return redirect(url_for("license_page"))
        base = broker_url()
        if not base or not broker_public_key_pem():
            flash("Kết nối qua AdFlow chưa sẵn sàng trên bản này.")
            return redirect(url_for("settings"))
        der, pub, nonce = new_exe_key()
        store.put_broker_session(nonce, encrypt(store.token_key, pkcs8_b64(der)))
        try:
            authorize = broker_start(
                base,
                {
                    "license": store.read_license_token(),
                    "installation_id": iid,
                    "exe_pub": b64u_encode(pub),
                    "port": int(config.port),
                    "nonce": nonce,
                },
                timeout=START_TIMEOUT,
            )
        except BrokerError as exc:
            flash(str(exc))
            return redirect(url_for("settings"))
        return redirect(authorize)

    @app.get("/broker/finish")
    def broker_finish():
        if request.args.get("error"):
            code = re.sub(r"[^0-9A-Za-z_-]", "", request.args.get("error") or "")[:40]
            rid = re.sub(r"[^0-9A-Za-z_-]", "", request.args.get("rid") or "")[:80]
            mapped = {
                "access_denied": "access_denied",
            }.get(code, "tiktok_error" if code else "unknown")
            if code in {"40100", "40016"}:
                mapped = "rate_limited"
            return _broker_error(mapped, rid)
        return _broker_finish_values(request.args.get("r") or "", request.args.get("sig") or "", request.args.get("n") or "")

    @app.get("/callback")
    def callback():
        if request.args.get("error"):
            return redirect(url_for("auth_error", code="tiktok"))
        return _finish_oauth(request.args.get("auth_code") or request.args.get("code") or "", request.args.get("state") or "")

    @app.route("/manual-code", methods=["GET", "POST"])
    @app.route("/manual_code", methods=["GET", "POST"])
    def manual_code():
        if _oauth_is_broker():
            abort(404)
        if not config.support_manual_code:
            abort(404)
        if not g.license.allows("oauth"):
            abort(403)
        from rcflow import auth_code_from_text, is_broker_paste

        state = session.get("oauth_state") or ""
        if request.method == "POST":
            pasted = (request.form.get("redirect_text") or "").strip()
            auth_code = (request.form.get("auth_code") or "").strip()
            if is_broker_paste(pasted) or is_broker_paste(auth_code):
                return render(
                    "manual_code.html",
                    state=state,
                    support_enabled=True,
                    oauth_mode="byo",
                    manual_error="Không nhận mã dán tay cho kết nối AdFlow. Hãy thử lại.",
                ), 400
            if not auth_code:
                auth_code = auth_code_from_text(pasted)
            if not state or request.form.get("state") != state:
                flash("State OAuth không khớp. Hãy bấm Kết nối TikTok lại.")
                return render("manual_code.html", state=state, support_enabled=True, oauth_mode="byo", manual_error="State OAuth không khớp. Hãy bấm Kết nối TikTok lại."), 400
            return _finish_oauth(auth_code, state)
        return render("manual_code.html", state=state, support_enabled=True, oauth_mode="byo")

    def _finish_oauth(auth_code: str, state: str):
        try:
            bound = str(session.get("oauth_state") or "")
            if not auth_code or not state or not bound or len(bound) != len(state) or not hmac.compare_digest(bound, state):
                return redirect(url_for("auth_error", code="state"))
            if not store.consume_state(state):
                return redirect(url_for("auth_error", code="state"))
            app_id, secret = app_credentials()
            if not secret:
                return redirect(url_for("auth_error", code="secret"))
            try:
                data = TikTokAPI(config.api_base).exchange_token(app_id, secret, auth_code)
                store.save_token(data.get("access_token") or "", data.get("advertiser_ids") or [], data.get("scope"))
            except TikTokError:
                return redirect(url_for("auth_error", code="tiktok"))
            store.audit("oauth", "đã lưu token mã hoá", _actor(), request.remote_addr or "")
            saved = str(data.get("access_token") or "")
            try:
                warnings = sync_from_tiktok() or []
            except Exception as exc:
                app_secret = config.app_secret or store.get_secret_setting("app_secret")
                detail = _safe_detail(exc, saved, app_secret)
                _log.error("oauth sync failed: %s", detail)
                flash("Đồng bộ sau OAuth thất bại: " + (detail or "lỗi không xác định"))
            else:
                if warnings:
                    app_secret = config.app_secret or store.get_secret_setting("app_secret")
                    flash(_redact_secrets(" ".join(warnings), saved, app_secret))
            flash("Đã kết nối TikTok.")
            return redirect(url_for("index"))
        finally:
            session.pop("oauth_state", None)

    @app.get("/auth_error")
    @app.get("/auth-error")
    def auth_error():
        code = re.sub(r"[^0-9A-Za-z_-]", "", request.args.get("code") or "")[:40]
        rid = re.sub(r"[^0-9A-Za-z0-9_-]", "", request.args.get("rid") or "")[:80]
        message = _auth_error_message(code, rid)
        detail = ""
        if re.fullmatch(r"\d{1,8}", code):
            detail = f"code={code}"
        if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", rid):
            detail = (detail + " | " if detail else "") + f"request_id={rid}"
        return render(
            "auth_error.html",
            title="Đăng nhập chưa thành công",
            message=message,
            detail=detail,
            seller=[],
        ), 400

    def _remember_account(result: dict) -> None:
        if result.get("refresh"):
            store.set_secret_setting("account_refresh", str(result["refresh"]))
        store.set_setting("account_email", str(result.get("email") or ""))
        store.set_setting("account_tier", str(result.get("tier") or ""))
        store.set_setting("account_plan_exp", str(int(result.get("plan_exp") or 0)))
        store.set_setting("account_last_refresh", str(int(time.time())))
        store.set_setting("account_error", "")

    def account_refresh_once(force: bool = False) -> str:
        """Làm mới license từ tài khoản online. Trả '' nếu ổn/không cần, hoặc câu lỗi tiếng Việt."""
        if email_login:
            return _v2_refresh_once(force)
        refresh = store.get_secret_setting("account_refresh") if store.get_setting("account_email") else ""
        base = broker_url()
        if not refresh or not base:
            return ""
        last = int(store.get_setting("account_last_refresh") or 0)
        lic_exp = int(getattr(license_state(), "exp", 0) or 0)
        due = force or time.time() - last > 20 * 3600 or (lic_exp and lic_exp - time.time() < 3 * 86400)
        if not due:
            return ""
        try:
            result = account_refresh(base, store.installation_id(), refresh, timeout=START_TIMEOUT)
        except BrokerError as exc:
            if exc.code in ("network", "rate_limited", "not_configured"):
                return str(exc)
            store.set_setting("account_error", str(exc))
            return str(exc)
        checked = _verify_license(
            result["license"], public_key, mode=config.mode, installation_id=store.installation_id(), require_installation_id=config.mode != "mock"
        )
        if not checked.valid:
            return checked.reason
        store.save_license(result["license"])
        _remember_account(result)
        return ""

    app.extensions["adflow"]["account_refresh_once"] = account_refresh_once

    def _account_login_form(target: str):
        email = normalize_email(request.form.get("account_email") or "")
        password = request.form.get("account_password") or ""
        if not email or not password:
            message = "Nhập email và mật khẩu tài khoản AdFlow."
            session["license_error"] = message
            flash(message)
            return redirect(target)
        base = broker_url()
        if not base:
            flash("Bản này chưa nối máy chủ tài khoản AdFlow.")
            return redirect(target)
        import socket as _socket

        label = f"{'Mac' if sys.platform == 'darwin' else 'Windows' if sys.platform == 'win32' else 'Máy tính'} · {_socket.gethostname()[:40]}"
        try:
            result = account_login(base, email, password, store.installation_id(), label)
        except BrokerError as exc:
            session["license_error"] = str(exc)
            flash(str(exc))
            return redirect(target)
        checked = _verify_license(
            result["license"], public_key, mode=config.mode, installation_id=store.installation_id(), require_installation_id=config.mode != "mock"
        )
        if not checked.valid:
            session["license_error"] = checked.reason
            flash(checked.reason)
            return redirect(target)
        session.pop("license_error", None)
        store.save_license(result["license"])
        _remember_account(result)
        store.audit("license", f"account {checked.tier}", _actor(), request.remote_addr or "")
        flash(f"Đã đăng nhập tài khoản {email} · gói {checked.tier}.")
        return redirect(target)

    @app.post("/license/account-refresh")
    def license_account_refresh():
        if not g.user or g.user.get("role") != "admin":
            abort(403)
        problem = account_refresh_once(force=True)
        flash(problem or "Đã cập nhật gói từ tài khoản AdFlow.")
        return redirect(url_for("license_page"))

    @app.post("/support/report")
    def support_report():
        if not g.user:
            abort(403)
        from broker_client import BrokerError, send_report
        from redact import current_secrets, redact

        note = (request.form.get("note") or "").strip()[:1000]
        log_file = config.data_dir / "logs" / "adflow.log"
        try:
            with open(log_file, "rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 150_000))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            text = "(không có file nhật ký)"
        text = redact(text, *current_secrets())
        body = {
            "installation_id": store.installation_id(),
            "version": __import__("version").APP_VERSION,
            "email": store.get_setting("account_email") or "",
            "note": note,
            "log": f"mode={config.mode} os={sys.platform}\n{text}",
        }
        try:
            report_id = send_report(account_url() if email_login else broker_url(), body)
        except BrokerError as exc:
            flash(str(exc))
        else:
            flash(f"Đã gửi báo lỗi #{report_id}. Người bán sẽ xem và liên hệ lại. {SELLER_CONTACT}")
        return redirect(request.referrer or url_for("help_page"))

    def check_update_once(force: bool = False) -> None:
        if config.mode == "mock" and not force:
            return
        last = float(store.get_setting("update_checked_at") or 0)
        if not force and time.time() - last < 4 * 3600:
            # Đã có thông tin gần đây: vẫn bảo đảm bộ cài bản mới được tải (vd sau khi mở lại app).
            _maybe_download_update()
            return
        from broker_client import BrokerError, latest_release

        try:
            info = latest_release(account_url() if email_login else broker_url())
        except BrokerError:
            return
        store.set_setting("update_checked_at", str(int(time.time())))
        store.set_setting("update_version", info.get("version", ""))
        store.set_setting("update_url", info.get("url", ""))
        store.set_setting("update_notes", info.get("notes", ""))
        store.set_setting("update_sha256", info.get("sha256", ""))
        _maybe_download_update()

    def _maybe_download_update() -> None:
        """V3: có bản mới hơn + SHA-256 → tải nền bộ cài (chỉ bản đóng gói Windows)."""
        version = store.get_setting("update_version") or ""
        if not updater.can_self_update() or not updater.is_newer(version, __import__("version").APP_VERSION):
            return
        app.extensions["adflow"]["updater"].start(
            version, store.get_setting("update_url") or "", store.get_setting("update_sha256") or "", store.get_setting("update_notes") or ""
        )

    app.extensions["adflow"]["check_update_once"] = check_update_once

    @app.get("/api/update/status")
    def update_status():
        version = store.get_setting("update_version") or ""
        newer = updater.is_newer(version, __import__("version").APP_VERSION)
        return jsonify({"ok": True, "newer": newer, "version": version, **(app.extensions["adflow"]["updater"].snapshot() if newer else {"status": "idle"})})

    @app.post("/update/install")
    def update_install():
        """Khách bấm «Cập nhật ngay»: chạy bộ cài im lặng rồi thoát app; bộ cài tự mở lại app sau khi cài."""
        if not g.user:
            abort(403)
        worker = app.extensions["adflow"]["updater"]
        if not updater.can_self_update() or not worker.ready_path():
            flash("Bản mới chưa tải xong. Đợi thêm chút rồi bấm lại.")
            return redirect(request.referrer or url_for("index"))
        store.audit("app_update", store.get_setting("update_version") or "", _actor(), request.remote_addr or "")
        logging.getLogger("adflow").info("cập nhật lên %s: chạy bộ cài và thoát app", store.get_setting("update_version"))
        worker.launch_installer(app.extensions["adflow"].get("update_runner"))
        exit_hook = app.extensions["adflow"].get("update_exit") or (lambda: os._exit(0))
        threading.Timer(1.5, exit_hook).start()
        return render("updating.html", version=store.get_setting("update_version") or "")

    @app.post("/license/account-logout")
    def license_account_logout():
        if not g.user or g.user.get("role") != "admin":
            abort(403)
        if email_login:
            return logout()
        store.set_secret_setting("account_refresh", "")
        for key in ("account_email", "account_tier", "account_plan_exp", "account_error"):
            store.set_setting(key, "")
        flash("Đã đăng xuất tài khoản AdFlow trên máy này. License hiện tại dùng tới hết hạn.")
        return redirect(url_for("license_page"))

    def _activate_license():
        if not g.user or g.user.get("role") != "admin":
            abort(403)
        token = (request.form.get("license_key") or "").strip()
        nxt = request.form.get("next") or ""
        target = url_for("onboarding", step="license") if nxt == "onboarding" else url_for("license_page")
        if request.form.get("account_email") is not None and not token:
            return _account_login_form(target)
        if is_short_key(token):
            # Key bán sẵn ADFLOW-XXXX-XXXX-XXXX: máy chủ gắn key với máy này (kèm email khách) rồi trả license adflow1.
            email = normalize_email(request.form.get("email") or "")
            if not email:
                message = ACTIVATE_ERRORS["email_invalid"]
                session["license_error"] = message
                flash(message)
                return redirect(target)
            try:
                token = broker_activate(broker_url(), token, store.installation_id(), email)
            except BrokerError as exc:
                session["license_error"] = str(exc)
                flash(str(exc))
                return redirect(target)
        result = _verify_license(
            token,
            public_key,
            mode=config.mode,
            installation_id=store.installation_id(),
            require_installation_id=config.mode != "mock",
        )
        if not result.valid:
            session["license_error"] = result.reason
            flash(result.reason)
        else:
            session.pop("license_error", None)
            store.save_license(token)
            store.audit("license", result.tier, _actor(), request.remote_addr or "")
            flash(f"Đã kích hoạt gói {result.tier}.")
        return redirect(target)

    @app.route("/license", methods=["GET", "POST"])
    @app.route("/license/packages", methods=["GET", "POST"])
    def license_page():
        if request.method == "POST":
            return _activate_license()
        from rcflow import lic_info

        lic = g.license
        info = lic_info(lic, store)
        return render(
            "license.html",
            license={
                "status": info["status"],
                "plan": info["plan"] or "basic",
                "key_masked": info["key_masked"],
                "expires_at": info["expires_at"],
                "days_left": info["days_left"],
                "seats_used": store.user_count(),
                "seats": "",
                "machine_id": info["installation_id"],
            },
            license_error=session.pop("license_error", None),
            lic_info=info,
        )

    @app.post("/license/activate")
    def license_activate():
        return _activate_license()

    @app.route("/identities", methods=["GET", "POST"])
    @feature_required("wizard")
    def identities_page():
        if request.method == "POST":
            try:
                api = client()
            except TikTokError as exc:
                flash(str(exc))
                return redirect(url_for("identities_page"))
            name = (request.form.get("display_name") or "").strip()
            advertiser_id = (request.form.get("advertiser_id") or "").strip()
            upload = request.files.get("avatar")
            if not name or not advertiser_id or not upload or not upload.filename:
                flash("Cần tên hiển thị, tài khoản và ảnh đại diện.")
                return redirect(url_for("identities_page"))
            safe_name, blob, problem = _normalize_image(_safe_filename(upload.filename), upload.read())
            if problem:
                flash(problem)
                return redirect(url_for("identities_page"))
            folder = config.data_dir / "uploads"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{secrets.token_hex(4)}-{safe_name}"
            path.write_bytes(blob)
            try:
                image = api.upload_image(advertiser_id, str(path))
                image_id = file_upload_id(image, "image_id")
                created = api.identity_create(
                    {
                        "advertiser_id": advertiser_id,
                        "display_name": name,
                        "image_uri": image_id,
                        "identity_type": "CUSTOMIZED_USER",
                    }
                )
            except TikTokError as exc:
                path.unlink(missing_ok=True)
                flash(str(exc))
                return redirect(url_for("identities_page"))
            identity_id = str((created or {}).get("identity_id") or "")
            if not identity_id:
                flash("TikTok không trả identity_id.")
                return redirect(url_for("identities_page"))
            store.save_identity(
                {
                    "identity_id": identity_id,
                    "advertiser_id": advertiser_id,
                    "identity_type": "CUSTOMIZED_USER",
                    "display_name": (created or {}).get("display_name") or name,
                    "image_uri": image_id,
                }
            )
            flash(f"Đã tạo danh tính {name}.")
            return redirect(url_for("identities_page"))
        return render("identities.html", identities=store.list_identities(), accounts=store.list_accounts())

    @app.route("/assets/users", methods=["GET"])
    @feature_required("asset_share")
    def assets_users():
        bc_id = request.args.get("bc_id") or (store.list_bcs()[0]["bc_id"] if store.list_bcs() else "")
        advertisers = []
        for row in store.list_accounts():
            advertisers.append(
                {
                    "advertiser_id": row["advertiser_id"],
                    "name": row.get("name") or "",
                    "bc_id_list": _memberships(row),
                    "bc_names": row.get("bc_name") or "",
                    "role": (row.get("bc_roles") or {}).get(bc_id) or "",
                    "status": row.get("status") or "",
                }
            )
        invites = [
            {
                "created_at": row.get("created_at") or "",
                "email": row.get("email") or "",
                "role": row.get("user_role") or row.get("role") or "",
                "accounts": row.get("bc_id") or "",
                "status": "sent",
            }
            for row in store.list_members(bc_id)
        ]
        return render(
            "assets_users.html",
            sandbox_notice=_sandbox_notice(),
            bc_id=bc_id,
            bcs=store.list_bcs(),
            members=store.list_members(bc_id),
            advertisers=advertisers,
            invites=invites,
            accounts=store.list_accounts(),
        )

    @app.post("/assets/users/invite")
    @feature_required("asset_share")
    @admin_required
    def assets_users_invite():
        if _sandbox_notice():
            flash("Mời thành viên không hỗ trợ trên Sandbox.")
            return redirect(url_for("assets_users"))
        bc_id = request.form.get("bc_id") or ""
        emails = [part.strip() for part in (request.form.get("emails") or "").split(",") if part.strip()]
        role = request.form.get("user_role") or "STANDARD"
        if role not in ("ADMIN", "STANDARD"):
            role = "STANDARD"
        try:
            data = client().bc_member_invite({"bc_id": bc_id, "emails": emails, "user_role": role})
            for row in data.get("list") or []:
                store.add_member(bc_id, row.get("email") or "", row.get("user_role") or role, row.get("user_id") or "")
            flash("Đã mời thành viên vào Business Center.")
        except TikTokError as exc:
            flash(str(exc))
        store.audit("bc_member_invite", bc_id, _actor(), request.remote_addr or "")
        return redirect(url_for("assets_users", bc_id=bc_id))

    @app.post("/assets/users/assign")
    @feature_required("asset_share")
    @admin_required
    def assets_users_assign():
        if _sandbox_notice():
            flash("Gán tài khoản không hỗ trợ trên Sandbox.")
            return redirect(url_for("assets_users"))
        body = {
            "bc_id": request.form.get("bc_id"),
            "user_id": request.form.get("user_id"),
            "asset_type": "ADVERTISER",
            "asset_id": request.form.get("advertiser_id"),
            "advertiser_role": request.form.get("advertiser_role") or "OPERATOR",
        }
        if body["advertiser_role"] not in ("ADMIN", "OPERATOR", "ANALYST"):
            body["advertiser_role"] = "OPERATOR"
        try:
            client().bc_asset_assign(body)
            flash("Đã gán quyền tài khoản quảng cáo.")
        except TikTokError as exc:
            flash(str(exc))
        store.audit("bc_asset_assign", body["asset_id"] or "", _actor(), request.remote_addr or "")
        return redirect(url_for("assets_users", bc_id=body["bc_id"]))

    TT_ROLE_CHOICES = {
        "ads": ["POST", "PUBLISH_VIDEO_ADS_ONLY"],
        "profile": ["POST", "PUBLISH_VIDEO_SHOW_ON_TT_PROFILE_AND_ADS"],
        "post": ["POST"],
    }

    def _autolink_data(bc_id: str) -> dict:
        """Đọc trực tiếp từ TikTok: thành viên, tài khoản TikTok (kênh), pixel, TKQC của một BC."""
        api = client()
        notes: list[str] = []
        try:
            members = _collect_members(api, bc_id)
            store.replace_members(bc_id, members)
        except TikTokError as exc:
            notes.append("Không đọc được thành viên BC: " + redact(str(exc)))
            members = [json.loads(row.get("raw_json") or "{}") or row for row in store.list_members(bc_id)]
        try:
            channels = _bc_tt_accounts(api, bc_id, {})
        except TikTokError as exc:
            notes.append("Không đọc được tài khoản TikTok của BC: " + redact(str(exc)))
            channels = []
        accounts = [row for row in store.list_accounts() if bc_id in _memberships(row)]
        ids = {str(row["advertiser_id"]) for row in accounts}
        pixels = [row for row in store.list_pixels()
                  if str(row.get("bc_id") or "") == bc_id or (builder.pixel_links(row) & ids)]
        return {"members": [m for m in members if m.get("user_id")], "channels": channels,
                "accounts": accounts, "pixels": pixels, "notes": notes}

    @app.get("/assets/pixel-owners")
    @feature_required("asset_share")
    def assets_pixel_owners():
        """Bảng chỉ đọc: mỗi pixel thuộc BC nào (hoặc thuộc riêng TKQC nào) và đang liên kết với những TKQC nào."""
        if request.args.get("refresh") and not _sandbox_notice():
            n = _refresh_account_pixels([row["advertiser_id"] for row in store.list_accounts()], budget=40.0)
            flash(f"Đã đọc lại pixel từ TikTok ({n} pixel).")
            return redirect(url_for("assets_pixel_owners", bc_id=request.args.get("bc_id") or "", q=request.args.get("q") or ""))
        bcs = {str(b["bc_id"]): b for b in store.list_bcs()}
        accounts = {str(a["advertiser_id"]): a for a in store.list_accounts()}
        want_bc = str(request.args.get("bc_id") or "")
        query = str(request.args.get("q") or "").strip().lower()
        rows = []
        for px in store.list_pixels():
            owner_bc = str(px.get("bc_id") or "")
            owner_adv = str(px.get("advertiser_id") or "")
            if owner_bc:
                owner_kind, owner_label = "bc", (bcs.get(owner_bc) or {}).get("name") or owner_bc
            elif owner_adv:
                acc = accounts.get(owner_adv) or {}
                via = [(bcs.get(b) or {}).get("name") or b for b in _memberships(acc)]
                owner_kind = "account"
                owner_label = f"TKQC {acc.get('name') or owner_adv}" + (f" (trong BC {', '.join(via)})" if via else "")
            else:
                owner_kind, owner_label = "unknown", "Chưa rõ"
            linked = sorted(builder.pixel_links(px))
            linked_rows = [{"id": adv, "name": (accounts.get(adv) or {}).get("name") or adv} for adv in linked]
            bcs_of_links = sorted({b for adv in linked for b in _memberships(accounts.get(adv) or {})})
            row = {
                "name": px.get("name") or px.get("pixel_name") or px.get("pixel_id"),
                "pixel_id": px.get("pixel_id"), "pixel_code": px.get("pixel_code") or "",
                "owner_kind": owner_kind, "owner_label": owner_label, "owner_bc": owner_bc,
                "linked": linked_rows,
                "link_bcs": [(bcs.get(b) or {}).get("name") or b for b in bcs_of_links],
            }
            if want_bc and owner_bc != want_bc and want_bc not in bcs_of_links:
                continue
            hay = " ".join([str(row["name"]), str(row["pixel_id"]), row["pixel_code"], row["owner_label"]] + [a["name"] + " " + a["id"] for a in linked_rows]).lower()
            if query and query not in hay:
                continue
            rows.append(row)
        rows.sort(key=lambda r: (r["owner_kind"] != "bc", str(r["owner_label"]).lower(), str(r["name"]).lower()))
        return render("assets_pixel_owners.html", rows=rows, bcs=list(bcs.values()), bc_id=want_bc, q=query)

    @app.get("/assets/auto-link")
    @feature_required("asset_share")
    @admin_required
    def assets_autolink():
        bcs = store.list_bcs()
        bc_id = request.args.get("bc_id") or (bcs[0]["bc_id"] if bcs else "")
        data = {"members": [], "channels": [], "accounts": [], "pixels": [], "notes": []}
        if _sandbox_notice():
            data["notes"].append("Liên kết tự động không hỗ trợ trên Sandbox.")
        elif bc_id:
            try:
                data = _autolink_data(str(bc_id))
            except TikTokError as exc:
                data["notes"].append(redact(str(exc)))
        return render("assets_autolink.html", bcs=bcs, bc_id=bc_id, results=None, **data)

    @app.post("/assets/auto-link")
    @feature_required("asset_share")
    @admin_required
    def assets_autolink_run():
        """Liên kết hàng loạt trong một BC. Mỗi cặp gọi TikTok riêng; lỗi cặp này không chặn cặp khác."""
        bc_id = str(request.form.get("bc_id") or "")
        if _sandbox_notice() or not bc_id:
            flash("Liên kết tự động không hỗ trợ trên Sandbox." if bc_id else "Chọn Business Center.")
            return redirect(url_for("assets_autolink", bc_id=bc_id))
        users = [u for u in request.form.getlist("user_id") if u][:50]
        pixel_ids = [p for p in request.form.getlist("pixel_id") if p][:20]
        channel_ids = [c for c in request.form.getlist("channel_id") if c][:50]
        account_ids = [a for a in request.form.getlist("advertiser_id") if a][:200]
        actions = set(request.form.getlist("action"))
        roles = TT_ROLE_CHOICES.get(request.form.get("tt_role") or "ads", TT_ROLE_CHOICES["ads"])
        acc_role = request.form.get("advertiser_role") or "OPERATOR"
        if acc_role not in ("ADMIN", "OPERATOR", "ANALYST"):
            acc_role = "OPERATOR"
        try:
            api = client()
        except TikTokError as exc:
            flash(redact(str(exc)))
            return redirect(url_for("assets_autolink", bc_id=bc_id))
        data = _autolink_data(bc_id)
        names = {
            **{str(m.get("user_id")): str(m.get("user_name") or m.get("user_email") or m.get("email") or m.get("user_id")) for m in data["members"]},
            **{str(c.get("asset_id")): str(c.get("asset_name") or c.get("asset_id")) for c in data["channels"]},
            **{str(a["advertiser_id"]): str(a.get("name") or a["advertiser_id"]) for a in data["accounts"]},
            **{str(p.get("pixel_id")): str(p.get("name") or p.get("pixel_name") or p.get("pixel_id")) for p in data["pixels"]},
        }
        results: list[dict] = []

        def run(kind: str, left: str, right: str, call) -> None:
            label = f"{names.get(left, left)} → {names.get(right, right)}"
            try:
                call()
                results.append({"kind": kind, "label": label, "ok": True, "detail": "Đã liên kết"})
            except TikTokError as exc:
                results.append({"kind": kind, "label": label, "ok": False, "detail": redact(str(exc))})

        if "pixel_account" in actions and pixel_ids and account_ids:
            for pid in pixel_ids:
                run("Pixel → TKQC", pid, f"{len(account_ids)} TKQC", lambda pid=pid: _link_pixel(api, bc_id, pid, account_ids))
        if "channel_account" in actions:
            for cid in channel_ids:
                for adv in account_ids:
                    run("Kênh → TKQC", cid, adv, lambda cid=cid, adv=adv: api.bc_tt_account_assign(bc_id, cid, adv))
        if "user_channel" in actions:
            for uid in users:
                for cid in channel_ids:
                    run("Người dùng → Kênh", uid, cid, lambda uid=uid, cid=cid: api.bc_asset_assign(
                        {"bc_id": bc_id, "user_id": uid, "asset_type": "TT_ACCOUNT", "asset_id": cid, "tt_account_roles": roles}))
        if "user_account" in actions:
            for uid in users:
                for adv in account_ids:
                    run("Người dùng → TKQC", uid, adv, lambda uid=uid, adv=adv: api.bc_asset_assign(
                        {"bc_id": bc_id, "user_id": uid, "asset_type": "ADVERTISER", "asset_id": adv, "advertiser_role": acc_role}))
        if not results:
            flash("Chưa có gì để liên kết: chọn ít nhất một việc và đủ hai phía (vd pixel và TKQC).")
            return redirect(url_for("assets_autolink", bc_id=bc_id))
        if any(r["ok"] for r in results if r["kind"] in ("Pixel → TKQC",)):
            _refresh_account_pixels(account_ids)
        if any(r["ok"] for r in results if r["kind"] == "Kênh → TKQC"):
            fresh: list[dict] = []
            for adv in account_ids:
                try:
                    for row in _response_rows(api.identity_get(adv, "BC_AUTH_TT", bc_id), "identity_list", "list", dicts=True):
                        stamped = _stamp_identity(row, adv)
                        stamped.setdefault("identity_type", "BC_AUTH_TT")
                        stamped.setdefault("identity_authorized_bc_id", bc_id)
                        fresh.append(stamped)
                except TikTokError:
                    continue
            if fresh:
                keys = {(str(r.get("advertiser_id")), str(r.get("identity_id"))) for r in fresh}
                kept = [r for r in store.list_identities() if (str(r.get("advertiser_id")), str(r.get("identity_id"))) not in keys]
                store.replace_identities(kept + fresh)
        store.audit("bc_autolink", f"{bc_id}: {sum(r['ok'] for r in results)}/{len(results)} OK", _actor(), request.remote_addr or "")
        data = _autolink_data(bc_id)
        return render("assets_autolink.html", bcs=store.list_bcs(), bc_id=bc_id, results=results, **data)

    PIXEL_LINKS_PER_PAGE = 300

    @app.get("/assets/pixels")
    @feature_required("asset_share")
    def assets_pixels():
        bcs = store.list_bcs()
        bc_id = request.args.get("bc_id") or (bcs[0]["bc_id"] if bcs else "")
        account_rows = store.list_accounts()
        names = {row["advertiser_id"]: row.get("name") or "" for row in account_rows}
        linked_here = {row["advertiser_id"] for row in account_rows if bc_id and bc_id in _memberships(row)}
        accounts_by_id = {item["advertiser_id"]: item for item in account_rows}
        all_pixels = store.list_pixels()
        bc_pixels = []
        pixel_links = []
        for row in all_pixels:
            pixel_advs = {str(item) for item in builder.pixel_links(row)}
            if bc_id and row.get("bc_id") and row.get("bc_id") != bc_id and not (pixel_advs & linked_here):
                continue
            events = [builder.event_code(ev) for ev in row.get("events") or []]
            pixel_bcs: list[str] = []
            if row.get("bc_id"):
                pixel_bcs.append(str(row["bc_id"]))
            for adv in pixel_advs:
                for bc in _memberships(accounts_by_id.get(adv) or {}):
                    if bc not in pixel_bcs:
                        pixel_bcs.append(bc)
            bc_pixels.append(
                {
                    "pixel_id": row.get("pixel_id"),
                    "pixel_name": row.get("name") or row.get("pixel_name"),
                    "bc_id": row.get("bc_id") or "",
                    "bc_ids": pixel_bcs,
                    "activity_status": row.get("activity_status") or "",
                    "events": events,
                }
            )
            for adv in builder.pixel_links(row):
                pixel_links.append(
                    {
                        "advertiser_id": adv,
                        "account_name": names.get(adv) or adv,
                        "pixel_id": row.get("pixel_id"),
                        "pixel_name": row.get("name") or row.get("pixel_name"),
                        "events": events,
                        "status": "shared",
                    }
                )
        # Bảng «Mapping hiện tại» có một dòng cho mỗi cặp (pixel, TKQC): pixel dùng chung cho hàng trăm TK
        # làm trang nặng hàng MB và trình duyệt đứng. Lọc + chia trang phía máy chủ.
        link_q = (request.args.get("q") or "").strip().casefold()
        if link_q:
            pixel_links = [
                item for item in pixel_links
                if link_q in f"{item['account_name']} {item['advertiser_id']} {item['pixel_name'] or ''} {item['pixel_id']}".casefold()
            ]
        link_total = len(pixel_links)
        link_pages = max(1, -(-link_total // PIXEL_LINKS_PER_PAGE))
        try:
            link_page = min(max(1, int(request.args.get("page") or 1)), link_pages)
        except ValueError:
            link_page = 1
        start = (link_page - 1) * PIXEL_LINKS_PER_PAGE
        pixel_links = pixel_links[start:start + PIXEL_LINKS_PER_PAGE]
        return render(
            "assets_pixels.html",
            sandbox_notice=_sandbox_notice(),
            bc_id=bc_id,
            bcs=bcs,
            pixels=all_pixels,
            bc_pixels=bc_pixels,
            pixel_links=pixel_links,
            link_total=link_total,
            link_page=link_page,
            link_pages=link_pages,
            link_q=request.args.get("q") or "",
            advertisers=[
                {
                    "advertiser_id": row["advertiser_id"],
                    "name": row.get("name") or "",
                    "bc_id_list": _memberships(row),
                    "bc_names": row.get("bc_name") or "",
                }
                for row in account_rows
            ],
            accounts=account_rows,
        )

    def _refresh_bc_accounts(api, bc_id: str) -> list[str]:
        """Đọc nhanh danh sách TKQC của MỘT Business Center (chỉ /bc/asset/get/) và gộp vào dữ liệu lưu.

        TKQC vừa thêm vào BC sau lần Đồng bộ cuối không có trong dữ liệu lưu nên trước đây bị coi là
        «khác Business Center» và không chia sẻ pixel được; Đồng bộ đầy đủ BC hàng trăm TK mất hàng chục phút.
        Trả về advertiser_id mới. Lỗi TikTok ném TikTokError cho nơi gọi xử lý.
        """
        bc = str(bc_id or "").strip()
        if not bc or config.mode == "sandbox":
            return []
        assets = _collect_assets(api, bc)
        added = store.merge_bc_accounts(bc, assets)
        if added:
            store.audit("bc_accounts_merge", f"{bc}: +{len(added)} TKQC", _actor(), request.remote_addr or "")
        return added

    def _share_allowed(owner_bc: str, ids: list[str]) -> tuple[list[str], list[str], str]:
        """TK được phép nhận pixel của owner_bc. TK chưa thấy trong BC thì đọc lại BC đó một lần rồi kiểm lại.

        Trả (allowed, rejected, lỗi đọc BC)."""
        def split() -> tuple[list[str], list[str]]:
            accounts = {row["advertiser_id"]: row for row in store.list_accounts()}
            ok = [adv for adv in ids if owner_bc and owner_bc in _memberships(accounts.get(adv) or {})]
            return ok, [adv for adv in ids if adv not in ok]

        allowed, rejected = split()
        error = ""
        if rejected and owner_bc:
            try:
                _refresh_bc_accounts(client(), owner_bc)
            except TikTokError as exc:
                error = redact(str(exc))
            else:
                allowed, rejected = split()
        return allowed, rejected, error

    @app.post("/assets/pixels/refresh-accounts")
    @feature_required("asset_share")
    def assets_pixels_refresh_accounts():
        bc_id = request.form.get("bc_id") or ""
        if _sandbox_notice():
            flash("Sandbox không có Business Center.")
            return redirect(url_for("assets_pixels"))
        try:
            added = _refresh_bc_accounts(client(), bc_id)
        except TikTokError as exc:
            flash(f"Không đọc được TKQC của Business Center: {redact(str(exc))}")
            return redirect(url_for("assets_pixels", bc_id=bc_id))
        if added:
            flash(f"Đã thêm {len(added)} TKQC mới của Business Center. Giờ có thể chia sẻ pixel cho các TK này.")
        else:
            flash("Danh sách TKQC của Business Center đã đầy đủ, không có TK mới.")
        return redirect(url_for("assets_pixels", bc_id=bc_id))

    @app.post("/assets/pixels/link")
    @feature_required("asset_share")
    def assets_pixels_link():
        if _sandbox_notice():
            flash("Liên kết pixel không hỗ trợ trên Sandbox.")
            return redirect(url_for("assets_pixels"))
        body = {
            "bc_id": request.form.get("bc_id"),
            "pixel_id": request.form.get("pixel_id"),
            "advertiser_ids": request.form.getlist("advertiser_ids") or request.form.getlist("ids"),
            "relation_status": request.form.get("relation_status") or "LINK",
        }
        if body["relation_status"] not in ("LINK", "UNLINK"):
            body["relation_status"] = "LINK"
        pixel = next((row for row in store.list_pixels() if str(row.get("pixel_id")) == str(body["pixel_id"])), None)
        owner_bc = (pixel or {}).get("bc_id") or body["bc_id"]
        if owner_bc:
            allowed_list, rejected, read_error = _share_allowed(str(owner_bc), list(body["advertiser_ids"]))
        else:
            known = {row["advertiser_id"] for row in store.list_accounts()}
            allowed_list = [adv for adv in body["advertiser_ids"] if adv in known]
            rejected = [adv for adv in body["advertiser_ids"] if adv not in known]
            read_error = ""
        body["advertiser_ids"] = allowed_list
        if read_error:
            flash(f"Không đọc lại được TKQC của Business Center: {read_error}")
        if rejected:
            flash("Bỏ qua tài khoản không thuộc Business Center của pixel (đã đọc lại từ TikTok): " + ", ".join(rejected))
        if rejected and not body["advertiser_ids"]:
            flash("Chỉ chia sẻ pixel cho tài khoản cùng Business Center.")
            return redirect(url_for("assets_pixels", bc_id=body["bc_id"]))
        try:
            _link_pixel(client(), body["bc_id"], body["pixel_id"], body["advertiser_ids"], body["relation_status"])
            sync_from_tiktok()
            flash("Đã cập nhật liên kết pixel.")
        except Exception as exc:
            secret = store.read_token("sandbox" if config.mode == "sandbox" else "live")
            detail = _safe_detail(exc, secret)
            _log.error("pixel link failed: %s", detail)
            flash(f"Không cập nhật được liên kết pixel: {detail or 'lỗi không xác định'}")
        store.audit("pixel_link", body["pixel_id"] or "", _actor(), request.remote_addr or "")
        return redirect(url_for("assets_pixels", bc_id=body["bc_id"]))

    @app.post("/assets/pixels/share")
    @feature_required("asset_share")
    def assets_pixels_share():
        return assets_pixels_link()

    @app.post("/assets/pixels/unlink")
    @feature_required("asset_share")
    def assets_pixels_unlink():
        if _sandbox_notice():
            flash("Liên kết pixel không hỗ trợ trên Sandbox.")
            return redirect(url_for("assets_pixels"))
        request.form  # relation comes from the dedicated field below
        body = {
            "bc_id": request.form.get("bc_id") or "",
            "pixel_id": request.form.get("pixel_id"),
            "advertiser_ids": [request.form.get("advertiser_id") or ""],
            "relation_status": "UNLINK",
        }
        try:
            _link_pixel(client(), body["bc_id"], body["pixel_id"], body["advertiser_ids"], body["relation_status"])
            sync_from_tiktok()
            flash("Đã gỡ pixel khỏi tài khoản.")
        except Exception as exc:
            secret = store.read_token("sandbox" if config.mode == "sandbox" else "live")
            detail = _safe_detail(exc, secret)
            _log.error("pixel unlink failed: %s", detail)
            flash(f"Không gỡ được pixel: {detail or 'lỗi không xác định'}")
        return redirect(url_for("assets_pixels", bc_id=body["bc_id"]))

    @app.post("/connections/<int:cid>/refresh")
    @feature_required("accounts")
    def refresh(cid: int):
        return sync()

    @app.post("/connections/refresh-all")
    @feature_required("accounts")
    def refresh_all():
        return sync()

    @app.post("/connections/<int:cid>/rename")
    @feature_required("accounts")
    def rename(cid: int):
        store.set_setting("connection_label", (request.form.get("label") or "").strip())
        flash("Đã lưu tên kết nối.")
        return redirect(url_for("index"))

    @app.post("/connections/<int:cid>/delete")
    @feature_required("accounts")
    @admin_required
    def delete(cid: int):
        _revoke_broker_tokens("sandbox" if config.mode == "sandbox" else "live")
        store.clear_token(config.mode)
        flash("Đã xoá kết nối TikTok khỏi máy này.")
        return redirect(url_for("index"))

    @app.route("/export.csv", methods=["GET", "POST"])
    @feature_required("accounts")
    def export_csv():
        chosen = set(request.form.getlist("ids"))
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["advertiser_id", "name", "status", "currency", "balance", "business_centers"])
        for row in store.list_accounts():
            if chosen and row["advertiser_id"] not in chosen:
                continue
            writer.writerow([
                csv_cell(row["advertiser_id"]),
                csv_cell(row.get("name") or ""),
                csv_cell(row.get("status") or ""),
                csv_cell(row.get("currency") or ""),
                csv_cell(row.get("balance") or 0),
                csv_cell(row.get("bc_name") or ""),
            ])
        data = io.BytesIO(buffer.getvalue().encode("utf-8-sig"))
        return send_file(data, mimetype="text/csv", as_attachment=True, download_name="advertisers.csv")

    @app.post("/accounts/import")
    @feature_required("accounts")
    def accounts_import():
        upload = request.files.get("file")
        if not upload:
            flash("Thiếu file CSV.")
            return redirect(url_for("index"))
        raw = upload.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("CSV phải là UTF-8.")
            return redirect(url_for("index"))
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or "advertiser_id" not in reader.fieldnames:
            flash("CSV thiếu cột advertiser_id.")
            return redirect(url_for("index"))
        known = {row["advertiser_id"] for row in store.list_accounts()}
        chosen = []
        for row in reader:
            adv = (row.get("advertiser_id") or "").strip()
            if not adv:
                continue
            if adv[:1] in ("=", "+", "-", "@", "\t", "\r"):
                flash("CSV có ô công thức. Dòng đó bị bỏ.")
                continue
            if adv in known:
                chosen.append(adv)
        if not chosen:
            flash("Không có tài khoản hợp lệ trong CSV.")
            return redirect(url_for("index"))
        session["selected"] = chosen
        flash(f"Đã chọn {len(chosen)} tài khoản từ CSV.")
        return redirect(url_for("index"))

    @app.post("/templates/<int:tid>/duplicate")
    @feature_required("templates")
    def template_duplicate(tid: int):
        stored = store.get_template(tid)
        if not stored:
            abort(404)
        store.save_template(stored["name"] + " (bản sao)", stored.get("spec") or {})
        flash("Đã nhân bản mẫu.")
        return redirect(url_for("templates_list"))

    @app.post("/templates/<int:tid>/delete")
    @feature_required("templates")
    def template_delete(tid: int):
        store.delete_template(tid)
        flash("Đã xoá mẫu.")
        return redirect(url_for("templates_list"))

    @app.route("/ai", methods=["GET", "POST"])
    @feature_required("monitor")
    def ai_page():
        if request.method == "POST":
            action = request.form.get("action")
            if action == "rule":
                try:
                    threshold = float(request.form.get("threshold") or 0)
                    percent = float(request.form.get("action_percent") or 10)
                    if threshold != threshold or percent != percent:
                        raise ValueError
                except (TypeError, ValueError):
                    flash("Ngưỡng và phần trăm phải là số.")
                    return redirect(url_for("ai_page"))
                mode = request.form.get("rule_mode") or "dry_run"
                if mode not in ("dry_run", "ask", "auto_limited", "full_auto"):
                    mode = "dry_run"
                if mode in ("auto_limited", "full_auto") and (not g.user or g.user.get("role") != "admin"):
                    abort(403)
                rule_name = request.form.get("name") or "Luật mới"
                rule_action = request.form.get("rule_action") or "notify_only"
                store.add_rule(
                    {
                        "name": rule_name,
                        "metric": request.form.get("metric") or "cpa",
                        "threshold": threshold,
                        "action": rule_action,
                        "action_percent": percent,
                        "mode": mode,
                        "advertiser_id": request.form.get("advertiser_id") or "",
                    }
                )
                store.audit("ai_rule", f"{mode} {rule_action} {rule_name}", _actor(), request.remote_addr or "")
                flash("Đã thêm luật.")
            elif action == "caps":
                if not g.user or g.user.get("role") not in ("admin", "approver"):
                    abort(403)
                try:
                    caps = monitor_mod.parse_caps(request.form)
                except ValueError as exc:
                    flash(str(exc))
                    return redirect(url_for("ai_page"))
                monitor_mod.save_caps(store, caps)
                flash("Đã lưu trần an toàn.")
            elif action == "run":
                if not g.user or g.user.get("role") != "admin":
                    abort(403)
                results = run_monitor_cycle(app, actor=_actor())
                store.audit("ai_run", f"{len(results)} hành động", _actor(), request.remote_addr or "")
                flash("Đã chạy một vòng kiểm tra.")
            elif action == "emergency":
                turning_off = request.form.get("enabled") != "1"
                if turning_off and (not g.user or g.user.get("role") != "admin"):
                    abort(403)
                store.set_setting("monitor_emergency", "0" if turning_off else "1")
                store.audit("ai_emergency", "off" if turning_off else "on", _actor(), request.remote_addr or "")
                if request.form.get("enabled") == "1":
                    try:
                        errors = _stop_all(api_client, store)
                    except Exception as exc:
                        secret = store.read_token("sandbox" if config.mode == "sandbox" else "live")
                        detail = _safe_detail(exc, secret)
                        _log.error("stopall failed: %s", detail)
                        errors = [detail or "lỗi không xác định"]
                    flash("Đã dừng khẩn cấp." if not errors else "Dừng khẩn cấp có lỗi: " + "; ".join(errors))
                else:
                    store.set_setting("launch_halt", "0")
                    store.audit("launch_halt_clear", "bỏ dừng khẩn cấp", _actor(), request.remote_addr or "")
                    jobs.resume_after_halt(confirmed=request.form.get("guard_confirm") == "1")
                    flash("Đã bỏ dừng khẩn cấp.")
            return redirect(url_for("ai_page"))
        return render(
            "monitor.html",
            rules=store.list_rules(),
            actions=store.list_actions(),
            caps=monitor_mod.load_caps(store),
            emergency=store.get_setting("monitor_emergency") == "1",
            accounts=store.list_accounts(),
        )

    @app.post("/ai/actions/<int:action_id>/approve")
    @feature_required("monitor")
    def approve_action(action_id: int):
        if not g.user or g.user.get("role") not in ("admin", "approver"):
            abort(403)
        error = _resolve_action(store, api_client, action_id, approved=True, actor=_actor())
        flash(error or "Đã duyệt hành động.")
        return redirect(url_for("ai_page"))

    @app.post("/ai/actions/<int:action_id>/reject")
    @feature_required("monitor")
    def reject_action(action_id: int):
        if not g.user or g.user.get("role") not in ("admin", "approver"):
            abort(403)
        _resolve_action(store, api_client, action_id, approved=False, actor=_actor())
        return redirect(url_for("ai_page"))

    @app.post("/telegram/webhook")
    def telegram_webhook():
        expected = env("ADFLOW_TELEGRAM_SECRET", "")
        sent = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not expected or len(sent) != len(expected) or not hmac.compare_digest(sent, expected):
            abort(404)
        update = request.get_json(silent=True) or {}
        message = update.get("message") or {}
        callback = update.get("callback_query") or {}
        chat = str((message.get("chat") or (callback.get("message") or {}).get("chat") or {}).get("id") or "")
        sender = str((message.get("from") or callback.get("from") or {}).get("id") or "")
        allowed_chat = env("ADFLOW_TELEGRAM_CHAT_ID", "")
        allowed_users = {part.strip() for part in env("ADFLOW_TELEGRAM_USER_IDS", "").split(",") if part.strip()}
        if not allowed_chat or len(chat) != len(allowed_chat) or not hmac.compare_digest(chat, allowed_chat):
            store.audit("telegram_denied", chat or "?", _actor(), request.remote_addr or "")
            abort(403)
        if allowed_users and sender not in allowed_users:
            abort(403)
        text = (message.get("text") or "").strip().lower()
        if text in ("/stopall", "/stop"):
            store.set_setting("monitor_emergency", "1")
            store.set_setting("launch_halt", "1")
            if not store.read_token("sandbox" if config.mode == "sandbox" else "live"):
                errors = ["Chưa kết nối TikTok."]
            else:
                errors = _stop_all(api_client, store, source="telegram", actor=f"{sender} chat:{chat}")
            detail = "; ".join(errors) if errors else "ok"
            store.audit("telegram_stopall", f"chat:{chat} {detail}", f"{sender} chat:{chat}", request.remote_addr or "")
            if errors:
                _telegram_note("Dừng khẩn cấp có lỗi: " + detail)
                return jsonify({"ok": False, "stopped": False, "errors": errors})
            _telegram_note("Đã dừng khẩn cấp.")
            return jsonify({"ok": True, "stopped": True})
        data = callback.get("data") or ""
        if ":" in data:
            kind, raw = data.split(":", 1)
            if raw.isdigit():
                error = _resolve_action(store, api_client, int(raw), approved=kind == "approve", actor=f"telegram:{sender}")
                if error:
                    _telegram_note(f"Duyệt hành động {raw} thất bại: {error}")
                    return jsonify({"ok": False, "error": error})
        return jsonify({"ok": True})

    @app.get("/creatives")
    @feature_required("wizard")
    def media_library():
        actor = getattr(g, "user", None) or {}
        rows = []
        for row in store.list_media():
            owner = (row.get("owner_email") or "").strip().lower()
            actor_email = (actor.get("email") or "").strip().lower()
            rows.append({**row, "can_delete": actor.get("role") == "admin" or (owner and owner == actor_email)})
        return render("media_library.html", rows=rows)

    @app.post("/creatives/upload")
    @feature_required("wizard")
    def upload_creative():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            abort(400)
        import imagefit

        safe_name = _safe_filename(upload.filename)
        if not safe_name.lower().endswith((".mp4", ".mov") + imagefit.IMAGE_EXTS):
            flash("Chỉ nhận video mp4, mov và ảnh jpg, png (WebP, JFIF tự chuyển).")
            return redirect(url_for("media_library"))
        blob = upload.read()
        if not safe_name.lower().endswith((".mp4", ".mov")):
            safe_name, blob, problem = _normalize_image(safe_name, blob)
            if problem:
                flash(problem)
                return redirect(url_for("media_library"))
        if not _magic_ok(safe_name, blob):
            flash("Nội dung file không khớp định dạng ảnh hoặc video.")
            return redirect(url_for("media_library"))
        digest = hashlib.sha256(blob).hexdigest()
        owner = (getattr(g, "user", None) or {}).get("email") or ""
        existing = store.find_media_by_hash(digest, owner)
        if existing:
            flash("File này đã có trong thư viện.")
            return redirect(url_for("media_library"))
        folder = config.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{secrets.token_hex(6)}-{safe_name}"
        path.write_bytes(blob)
        media_id = None
        try:
            selected = [item for item in (session.get("selected") or []) if item]
            advertiser_id = selected[0] if selected else ((store.list_accounts() or [{}])[0].get("advertiser_id") or "")
            api = client()
            if safe_name.lower().endswith((".jpg", ".jpeg", ".png")):
                data = api.upload_image(advertiser_id, str(path))
                image_id = file_upload_id(data, "image_id")
                store.add_media(safe_name, len(blob), str(path), image_id, "image", owner, digest)
                flash(f"Đã tải ảnh. image_id = {image_id}")
            else:
                data = api.upload_video(advertiser_id, str(path))
                video_id = file_upload_id(data, "video_id")
                media_id = store.add_media(safe_name, len(blob), str(path), video_id, "video", owner, digest)
                if video_id and advertiser_id:
                    store.save_media_video(int(media_id), advertiser_id, video_id)
                flash(f"Đã tải video. video_id = {video_id}")
        except Exception as exc:
            path.unlink(missing_ok=True)
            if media_id:
                store.delete_media(int(media_id))
            if isinstance(exc, TikTokError):
                flash(str(exc))
                return redirect(url_for("media_library"))
            raise
        return redirect(url_for("media_library"))

    @app.post("/media/<int:mid>/delete")
    @feature_required("wizard")
    def delete_media(mid: int):
        row = store.get_media(mid)
        if not row:
            abort(404)
        actor = (getattr(g, "user", None) or {})
        owner = (row.get("owner_email") or "").strip().lower()
        actor_email = (actor.get("email") or "").strip().lower()
        if actor.get("role") != "admin" and (not owner or owner != actor_email):
            abort(403)
        used = store.media_is_referenced(mid)
        if used:
            flash(used)
            return redirect(_safe_return_path(request.referrer, url_for("media_library")))
        path = Path(row.get("path") or "")
        uploads = (config.data_dir / "uploads").resolve()
        others = [item for item in store.list_media() if item["id"] != mid and item.get("path") == row.get("path")]
        if not others:
            try:
                resolved = path.resolve()
                if resolved.is_relative_to(uploads) and resolved.is_file():
                    resolved.unlink()
            except OSError:
                pass
        store.delete_media(mid)
        store.audit("delete_media", str(mid), _actor(), request.remote_addr or "")
        flash("Đã xoá video khỏi thư viện.")
        return redirect(_safe_return_path(request.referrer, url_for("template_edit")))

    @app.errorhandler(400)
    def bad(err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "CSRF hoặc dữ liệu không hợp lệ."}), 400
        return render("auth_error.html", message="Yêu cầu bị từ chối (CSRF hoặc dữ liệu)."), 400

    @app.errorhandler(403)
    def denied(err):
        return render("auth_error.html", message="Bạn không có quyền thực hiện thao tác này."), 403

    @app.errorhandler(404)
    def missing(err):
        return render("auth_error.html", message="Không tìm thấy trang."), 404

    @app.errorhandler(413)
    def too_large(err):
        return render("auth_error.html", message="File vượt quá 500MB (giới hạn của TikTok). Hãy nén video rồi tải lại."), 413

    @app.errorhandler(429)
    def limited(err):
        return render("auth_error.html", title="Đăng nhập tạm khoá", message="Bạn đã thử đăng nhập quá nhiều lần. Hãy đợi vài phút rồi thử lại."), 429

    store.purge_wizard_drafts(24)
    store.recover_stuck_launches(0)
    warning = telegram_config_warning()
    if warning:
        logging.getLogger("adflow").warning(warning)
    if start_scheduler:
        _start_scheduler(app)
    jobs.resume_incomplete()
    from rcflow import attach

    attach(
        app,
        store=store,
        config=config,
        render=render,
        license_state=license_state,
        oauth_is_broker=_oauth_is_broker,
    )
    return app


class _Labels:
    LEGACY_DEADLINE = "31/12/2026"
    CURRENCIES = ["VND", "USD", "GBP", "EUR"]
    AGE_GROUPS = [
        ("AGE_13_17", "13–17"),
        ("AGE_18_24", "18–24"),
        ("AGE_25_34", "25–34"),
        ("AGE_35_44", "35–44"),
        ("AGE_45_54", "45–54"),
        ("AGE_55_100", "55+"),
    ]
    GENDERS = [("GENDER_UNLIMITED", "Tất cả"), ("GENDER_MALE", "Nam"), ("GENDER_FEMALE", "Nữ")]
    OPT_EVENTS = [
        ("COMPLETE_PAYMENT", "Hoàn tất thanh toán"),
        ("ADD_TO_CART", "Thêm vào giỏ"),
        ("FORM", "Gửi form"),
        ("INITIATE_CHECKOUT", "Bắt đầu thanh toán"),
        ("PAGE_VIEW", "Xem trang"),
        ("CONTACT", "Liên hệ"),
        ("SHOPPING", "Mua sắm"),
        ("ON_WEB_DETAIL", "Xem nội dung"),
        ("BUTTON", "Bấm nút"),
        ("ON_WEB_REGISTER", "Đăng ký trên web"),
        ("CONSULT", "Tư vấn"),
        ("ON_WEB_SUBSCRIBE", "Đăng ký nhận tin"),
    ]
    CTAS = [("SHOP_NOW", "Mua ngay"), ("LEARN_MORE", "Tìm hiểu thêm"), ("SIGN_UP", "Đăng ký"), ("CONTACT_US", "Liên hệ")]

    @staticmethod
    def objective_label(key):
        return builder.objective_label(str(key or ""))

    @staticmethod
    def merged_template(data):
        base = {
            "mode": "smart_plus",
            "objective": "WEB_CONVERSIONS",
            "budget_level": "adgroup",
            "budget_type": "daily",
            "budgets": {"VND": 0, "USD": 0, "GBP": 0, "EUR": 0},
            "videos": [],
            "status": "DISABLE",
            "identity_mode": "tiktok",
        }
        incoming = data or {}
        if isinstance(incoming, dict) and "campaign" in incoming and "objective" not in incoming:
            camp = incoming.get("campaign") or {}
            stored_map = camp.get("budget_by_currency") if isinstance(camp.get("budget_by_currency"), dict) else None
            if stored_map:
                budgets = {"VND": 0, "USD": 0, "GBP": 0, "EUR": 0}
                for key, value in stored_map.items():
                    try:
                        budgets[str(key)] = float(value or 0)
                    except (TypeError, ValueError):
                        budgets[str(key)] = 0
            else:
                budgets = {"VND": 0, "USD": 0, "GBP": 0, "EUR": 0}
            base.update(
                {
                    "mode": "smart_plus" if incoming.get("mode") == "smart_plus" else "legacy",
                    "objective": camp.get("objective_type") or "TRAFFIC",
                    "budget_level": "campaign" if camp.get("budget_optimize_on") else "adgroup",
                    "budget_type": "lifetime" if camp.get("budget_mode") == "BUDGET_MODE_TOTAL" else "daily",
                    "budgets": budgets,
                    "status": camp.get("operation_status") or "DISABLE",
                    "identity_mode": "custom" if ((incoming.get("ad") or {}).get("identity_type") == "CUSTOMIZED_USER") else "tiktok",
                }
            )
        else:
            for key, value in incoming.items():
                if key == "budgets" and isinstance(value, dict):
                    base["budgets"].update(value)
                else:
                    base[key] = value
        return base


def _labels():
    return _Labels


def _nav(lic) -> list[dict]:
    items = [
        {"href": "/accounts", "label": "Tài khoản QC", "feature": "accounts"},
        {"href": "/campaigns/new", "label": "Tạo chiến dịch", "feature": "wizard"},
        {"href": "/bulk-mapping", "label": "Mapping", "feature": "bulk"},
        {"href": "/jobs", "label": "Tác vụ", "feature": "bulk"},
        {"href": "/assets/users", "label": "Thành viên BC", "feature": "asset_share"},
        {"href": "/assets/pixels", "label": "Pixel", "feature": "asset_share"},
        {"href": "/ai", "label": "Giám sát", "feature": "monitor"},
        {"href": "/settings", "label": "Cài đặt", "feature": ""},
        {"href": "/license", "label": "Giấy phép", "feature": ""},
    ]
    for item in items:
        item["locked"] = bool(item["feature"] and lic and not lic.allows(item["feature"]))
    return items


def _ensure_admin(store: Storage, mode: str = "mock") -> None:
    if store.user_count():
        return
    email = env("ADFLOW_ADMIN_EMAIL", "admin@adflow.local").strip().lower()
    password = env("ADFLOW_ADMIN_PASSWORD", "")
    if mode == "mock":
        password = password or "Adflow@123"
    elif not password or password == "Adflow@123":
        password = secrets.token_urlsafe(18)
        store.upsert_user(email, hash_password(password), "admin")
        store.set_setting("must_set_admin_password", "1")
        return
    store.upsert_user(email, hash_password(password), "admin")


def _protect_flask_secret(data_dir: Path, token_key: bytes) -> str:
    path = Path(data_dir) / "flask_secret"
    if path.exists():
        raw = path.read_text(encoding="utf-8").strip()
        if raw.startswith("enc:"):
            return decrypt(token_key, raw[4:])
        secret = raw or secrets.token_hex(32)
    else:
        secret = secrets.token_hex(32)
    path.write_text("enc:" + encrypt(token_key, secret), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return secret


def _display_job_name(job: dict, store: Storage) -> str:
    raw = (job.get("name") or "Chiến dịch").strip()
    if "{" not in raw:
        return raw
    first = (job.get("items") or [{}])[0]
    advertiser_id = str(first.get("advertiser_id") or "")
    account = next((row for row in store.list_accounts() if str(row.get("advertiser_id")) == advertiser_id), {})
    spec = {"campaign": {"campaign_name": raw}, "adgroup": {}, "ad": {}}
    builder.fill_name_tokens(
        spec,
        account.get("name") or advertiser_id or "tài khoản",
        advertiser_id,
        (first.get("overrides") or {}).get("_item_index", 0),
        account.get("currency") or "",
    )
    return spec["campaign"]["campaign_name"] or raw


_CSV_FORMULA_LEADS = set("=+-@|") | {"\uff1d", "\uff0b", "\uff0d", "\uff20", "\uff5c"}


def csv_cell(value) -> str:
    """Chặn công thức khi mở CSV bằng Excel/LibreOffice/Sheets.

    Bỏ qua mọi khoảng trắng Unicode, ký tự điều khiển và ký tự vô hình ở đầu (NBSP, zero-width,
    BOM, xuống dòng…) rồi mới xét ký tự đầu, kể cả dạng toàn-độ-rộng (＝＋－＠). Có nguy cơ thì
    thêm dấu nháy đơn ở đầu để ô được hiểu là chữ.
    """
    import unicodedata

    text = "" if value is None else str(value)
    if not text:
        return text
    index = 0
    while index < len(text):
        ch = text[index]
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            index += 1
            continue
        break
    leading_control = index > 0 and any(unicodedata.category(c) in ("Cc", "Cf") for c in text[:index])
    first = text[index] if index < len(text) else ""
    if leading_control or first in _CSV_FORMULA_LEADS:
        return "'" + text
    return text


def _safe_return_path(referrer: str | None, fallback: str) -> str:
    """Chỉ quay lại đường dẫn tương đối cùng origin. Không theo Referer ngoài."""
    from urllib.parse import urlparse

    raw = (referrer or "").strip()
    if not raw:
        return fallback
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        if parsed.netloc and parsed.netloc != (request.host or ""):
            return fallback
        path = parsed.path or ""
        query = parsed.query
    else:
        path = parsed.path or raw
        query = parsed.query
    if not path.startswith("/") or path.startswith("//") or "\\" in path or "\n" in path or "\r" in path:
        return fallback
    if query:
        return path + "?" + query
    return path


def _safe_filename(name: str) -> str:
    base = Path(name or "").name.replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-") else "_" for ch in base)
    cleaned = cleaned.strip("._")[:120]
    return cleaned or "video.mp4"


_HTML_MARKERS = (
    b"<html",
    b"<script",
    b"<!doctype",
    b"<svg",
    b"<iframe",
    b"<body",
    b"<img",
    b"<object",
    b"<math",
    b"<style",
    b"<meta",
    b"onload=",
    b"onerror=",
    b"onclick=",
    b"onmouseover=",
    b"javascript:",
    b"@import",
    b"xlink:",
)


_UTF16_TOKENS = tuple(
    token.decode("ascii").encode(encoding)
    for token in (b"<script", b"<object", b"<img", b"<svg", b"<iframe", b"<html", b"<embed", b"<form")
    for encoding in ("utf-16le", "utf-16be")
)
# Không có \s* lồng nhau. '<' + khoảng trắng không được làm regex quay lui.
_DANGEROUS_RE = re.compile(
    r"</?(?:[\w.-]+:)?(?:script|iframe|object|embed|svg|html|body|img|a|form|meta|link|style|base|frame|math|xml-stylesheet|button|input|portal|applet|isindex|video|audio|source|track)\b"
    r"|<\?xml-stylesheet"
    r"|(?<![\w:.-])on[a-z]{3,}="
    r"|formaction=|javascript:|data:text/html",
    re.I,
)
_MAX_MEDIA_ELEMENTS = 10000
_TEXT_BOXES = {b"free", b"skip", b"udta"}
_KNOWN_MEDIA_BOXES = _TEXT_BOXES | {
    b"ftyp", b"moov", b"moof", b"mdat", b"mfra", b"wide", b"uuid", b"meta", b"traf", b"trak",
    b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"mvhd", b"tkhd", b"mdhd", b"hdlr", b"stsd",
    b"stts", b"stsc", b"stsz", b"stco", b"co64", b"stss", b"ctts", b"sidx", b"mfhd", b"tfhd",
    b"tfdt", b"trun", b"trex", b"mehd", b"smhd", b"vmhd", b"dref", b"iods", b"esds", b"avc1",
    b"hvc1", b"mp4a", b"encv", b"enca", b"mvex", b"pssh",
}


_SCAN_CHUNK = 256 * 1024
_SCAN_OVERLAP = 512
_JS_TARGET = "javascript:"


def _pause_scan() -> None:
    """Nhường GIL giữa các khối để /healthz không đứng suốt lúc quét file lớn."""
    time.sleep(0)


def _chunk_has_stripped(blob: bytes, token: bytes, fold: bool = False) -> bool:
    """Tìm token kể cả khi NUL chèn giữa các byte. Vẫn nhường GIL theo khối."""
    if not blob or not token:
        return False
    needle = token.lower() if fold else token
    carry = b""
    offset = 0
    size = len(blob)
    keep = max(len(token) - 1, 1)
    while offset < size:
        end = min(size, offset + _SCAN_CHUNK)
        piece = (carry + blob[offset:end]).replace(b"\x00", b"")
        window = piece.lower() if fold else piece
        if needle in window:
            return True
        carry = piece[-keep:]
        _pause_scan()
        offset = end
    return False


def _mostly_text(blob: bytes) -> bool:
    if not blob:
        return False
    printable = 0
    offset = 0
    size = len(blob)
    while offset < size:
        end = min(size, offset + _SCAN_CHUNK)
        part = blob[offset:end]
        printable += sum(1 for byte in part if 32 <= byte < 127 or byte in (9, 10, 13))
        _pause_scan()
        offset = end
    return printable / size >= 0.9


def _region_is_text(blob: bytes) -> bool:
    printable = 0
    nuls = 0
    offset = 0
    size = len(blob)
    while offset < size:
        end = min(size, offset + _SCAN_CHUNK)
        for byte in blob[offset:end]:
            if byte == 0:
                nuls += 1
            elif 32 <= byte < 127 or byte in (9, 10, 13):
                printable += 1
        _pause_scan()
        offset = end
    if printable / size >= 0.9:
        return True
    stripped = size - nuls
    return bool(stripped) and printable / stripped >= 0.9 and stripped * 3 <= size


def _looks_like_xmp(blob: bytes) -> bool:
    # XMP và Apple plist (Photoshop lưu thông tin in trong APP13 «<!DOCTYPE plist …>») là metadata hợp lệ:
    # chỉ chặn nếu bên trong có thẻ/thuộc tính nguy hiểm. Trước đây mọi ảnh xuất từ Photoshop bị từ chối.
    return any(
        _chunk_has_stripped(blob, token, fold=True)
        for token in (b"<?xpacket", b"<x:xmpmeta", b"<xmpmeta", b"<!doctype plist", b"<plist")
    )


_ON_HANDLER = re.compile(r"(?<![\w:.-])on[a-z]{3,}=")


def _handler_after_any_tag(text: str, lookback: int = 240, tags: tuple[str, ...] | None = None) -> bool:
    """Một lượt tìm on*=, rồi nhìn lùi xem có <word. O(n) trên cả vùng. tags giới hạn tên thẻ khi quét byte nhị phân."""
    low = text.lower()
    for match in _ON_HANDLER.finditer(low):
        window = low[max(0, match.start() - lookback) : match.start()]
        marker = window.rfind("<")
        if marker < 0:
            continue
        cursor = marker + 1
        if cursor < len(window) and window[cursor] == "/":
            cursor += 1
        name: list[str] = []
        while cursor < len(window) and (window[cursor].isalnum() or window[cursor] in "-:"):
            name.append(window[cursor])
            cursor += 1
        tag = "".join(name)
        if not tag or not tag[0].isalpha():
            continue
        if tags is not None and tag not in tags:
            continue
        return True
    return False


def _advance_js(text: str, index: int = 0) -> tuple[bool, int]:
    target = _JS_TARGET
    for char in text.lower():
        if char.isspace():
            continue
        if index < len(target) and char == target[index]:
            index += 1
            if index == len(target):
                return True, index
        else:
            index = 1 if char == "j" else 0
    return False, index


def _walk_javascript(text: str) -> str:
    found, _index = _advance_js(text, 0)
    return _JS_TARGET if found else ""


def _dangerous_markup(blob: bytes) -> bool:
    """Quét cả vùng, từng khối, và nhường GIL sau mỗi khối. Không cắt ở 1 MB."""
    js = 0
    offset = 0
    size = len(blob)
    while offset < size:
        end = min(size, offset + _SCAN_CHUNK)
        begin = 0 if offset == 0 else max(0, offset - _SCAN_OVERLAP)
        window = html.unescape(blob[begin:end].replace(b"\x00", b"").decode("utf-8", "ignore"))
        if _DANGEROUS_RE.search(window) or _handler_after_any_tag(window):
            return True
        fresh = html.unescape(blob[offset:end].replace(b"\x00", b"").decode("utf-8", "ignore"))
        found, js = _advance_js(fresh, js)
        if found:
            return True
        _pause_scan()
        offset = end
    return False


def _html_in_region(blob: bytes, aggressive: bool = False) -> bool:
    """Vùng chữ chỉ chặn thẻ nguy hiểm. XMP và chú thích ảnh hợp lệ được giữ. Không quét mdat."""
    if not blob:
        return False
    if _looks_like_xmp(blob):
        return _dangerous_markup(blob)
    for token in _HTML_MARKERS:
        if _chunk_has_stripped(blob, token, fold=True):
            return True
    for token in _UTF16_TOKENS:
        if _chunk_has_stripped(blob, token, fold=False):
            return True
    if _region_is_text(blob):
        return _dangerous_markup(blob)

    def run_hit(run: bytearray) -> bool:
        if not run:
            return False
        raw = bytes(run)
        if len(raw) < 8 or b"<" not in raw:
            return False
        text = html.unescape(raw.replace(b"\x00", b"").decode("utf-8", "ignore"))
        if _handler_after_any_tag(text, lookback=48, tags=("details", "marquee", "video", "audio", "body", "svg")) or _walk_javascript(text) == "javascript:":
            return True
        for match in _DANGEROUS_RE.finditer(text):
            token = match.group(0).lstrip().lower()
            # `<a` đứng một mình rất hay gặp trong byte ngẫu nhiên, không phải thẻ.
            if token in ("<a", "</a"):
                continue
            start = match.start()
            if "<" in text[max(0, start - 6) : start + 1] or token.startswith("<"):
                return True
        return False

    run = bytearray()
    offset = 0
    size = len(blob)
    while offset < size:
        end = min(size, offset + _SCAN_CHUNK)
        for byte in blob[offset:end]:
            if 32 <= byte < 127:
                run.append(byte)
                continue
            if run_hit(run):
                return True
            run.clear()
        _pause_scan()
        offset = end
    return run_hit(run)


def _mp4_clean(blob: bytes) -> bool:
    """ISO-BMFF: ftyp đầu file, kích thước box hợp lệ, không dữ liệu thừa. Không quét payload mdat."""
    if len(blob) < 16 or blob[4:8] != b"ftyp":
        return False
    offset = 0
    size_total = len(blob)
    saw_media = False
    regions: list[bytes] = []
    boxes = 0
    while offset + 8 <= size_total:
        boxes += 1
        if boxes > _MAX_MEDIA_ELEMENTS:
            return False
        box_size = int.from_bytes(blob[offset : offset + 4], "big")
        box_type = blob[offset + 4 : offset + 8]
        header = 8
        if box_size == 1:
            if offset + 16 > size_total:
                return False
            box_size = int.from_bytes(blob[offset + 8 : offset + 16], "big")
            header = 16
        elif box_size == 0:
            box_size = size_total - offset
        if box_size < header or offset + box_size > size_total:
            return False
        if not all(32 <= byte < 127 for byte in box_type):
            return False
        if box_type in (b"mdat", b"moov", b"moof"):
            saw_media = True
        if box_type == b"mdat":
            regions.append((blob[offset : offset + header], False))
        else:
            payload = blob[offset + header : offset + box_size]
            regions.append((payload, _mostly_text(payload)))
        offset += box_size
    if offset != size_total or not saw_media:
        return False
    return not any(_html_in_region(part, aggressive) for part, aggressive in regions)


def _jpeg_clean(blob: bytes) -> bool:
    if len(blob) < 4 or not blob.startswith(b"\xff\xd8"):
        return False
    index = 2
    total = len(blob)
    regions = [blob[:2]]
    saw_eoi = False
    segments = 0
    while index < total:
        segments += 1
        if segments > _MAX_MEDIA_ELEMENTS:
            return False
        if blob[index] != 0xFF:
            return False
        while index < total and blob[index] == 0xFF:
            index += 1
        if index >= total:
            return False
        marker = blob[index]
        index += 1
        if marker == 0xD9:
            saw_eoi = True
            break
        if marker == 0xDA:
            if index + 2 > total:
                return False
            length = int.from_bytes(blob[index : index + 2], "big")
            if length < 2 or index + length > total:
                return False
            regions.append(blob[index : index + length])
            index += length
            while index + 1 < total:
                if blob[index] != 0xFF:
                    index += 1
                    continue
                nxt = blob[index + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    index += 2
                    continue
                if nxt == 0xD9:
                    index += 2
                    saw_eoi = True
                    break
                break
            if saw_eoi:
                break
            continue
        if marker in (0x01,) or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > total:
            return False
        length = int.from_bytes(blob[index : index + 2], "big")
        if length < 2 or index + length > total:
            return False
        regions.append(blob[index : index + length])
        index += length
    if not saw_eoi:
        return False
    if index != total:
        # Ảnh điện thoại hay gắn thêm dữ liệu sau EOI (Motion Photo, Samsung SEFT, MPF). Cho phép, vẫn quét đuôi.
        regions.append(blob[index:])
    return not any(_html_in_region(part, _mostly_text(part)) for part in regions)


def _png_clean(blob: bytes) -> bool:
    signature = b"\x89PNG\r\n\x1a\n"
    if not blob.startswith(signature) or len(blob) < 8:
        return False
    index = 8
    total = len(blob)
    regions = [blob[:8]]
    saw_iend = False
    chunks = 0
    while index + 12 <= total:
        chunks += 1
        if chunks > _MAX_MEDIA_ELEMENTS:
            return False
        length = int.from_bytes(blob[index : index + 4], "big")
        kind = blob[index + 4 : index + 8]
        if not all(65 <= byte <= 90 or 97 <= byte <= 122 for byte in kind):
            return False
        if index + 12 + length > total:
            return False
        if kind != b"IDAT":
            regions.append(kind + blob[index + 8 : index + 8 + length])
        index += 12 + length
        if kind == b"IEND":
            saw_iend = True
            break
    if not saw_iend:
        return False
    if index != total:
        regions.append(blob[index:])  # dữ liệu thừa sau IEND: cho phép, vẫn quét
    return not any(_html_in_region(part, _mostly_text(part)) for part in regions)


def _split_ids(raw: str) -> list[str]:
    ids: list[str] = []
    for part in (raw or "").replace(";", ",").replace("\n", ",").split(","):
        item = part.strip()
        if item and item not in ids:
            ids.append(item)
    return ids


def _apply_sandbox_env(store: Storage, config) -> None:
    """Headless sandbox: token từ env, lưu mã hoá, không ghi ra log."""
    if getattr(config, "mode", "") != "sandbox":
        return
    token = (env("ADFLOW_SANDBOX_ACCESS_TOKEN") or "").strip()
    if not token:
        return
    store.save_token(token, _split_ids(env("ADFLOW_SANDBOX_ADVERTISER_IDS") or ""), "sandbox")


def _normalize_image(safe_name: str, blob: bytes) -> tuple[str, bytes, str]:
    """Ảnh tải lên → (tên, dữ liệu, lỗi). Tự chuyển WebP/JFIF/ảnh đặt sai đuôi sang JPG/PNG chuẩn."""
    import imagefit

    if not safe_name.lower().endswith(imagefit.IMAGE_EXTS):
        return safe_name, blob, f"Ảnh {safe_name}: chỉ nhận ảnh JPG, PNG (WebP, JFIF, GIF, BMP tự chuyển)."
    try:
        name, data = imagefit.normalize_upload(safe_name, blob)
    except imagefit.ImageFitError as exc:
        return safe_name, blob, str(exc)
    if not _magic_ok(name, data):
        # Lỗi thật V1 (28/11): ảnh PNG thật (vd xuất từ Canva/Photoshop/điện thoại) có metadata hoặc phần đuôi
        # bị bộ quét coi là «nội dung lạ» và bị từ chối. Giờ vẽ lại ảnh từ điểm ảnh thành file sạch
        # (bỏ metadata, phần đuôi, mọi thứ ngoài điểm ảnh) rồi kiểm lại; chỉ từ chối khi không đọc được ảnh.
        try:
            name, data = imagefit.normalize_upload(safe_name, blob, force=True)
        except imagefit.ImageFitError as exc:
            return safe_name, blob, str(exc)
        if not _magic_ok(name, data):
            return name, data, f"Ảnh {safe_name} có nội dung lạ trong file nên AdFlow không nhận. Mở ảnh rồi lưu lại dạng JPG."
    return name, data, ""


def _magic_ok(name: str, blob: bytes) -> bool:
    lower = name.lower()
    if lower.endswith(".png"):
        return _png_clean(blob)
    if lower.endswith((".jpg", ".jpeg")):
        return _jpeg_clean(blob)
    if lower.endswith((".mp4", ".mov")):
        return _mp4_clean(blob)
    return False


def _shop_identity_options(rows: list[dict]) -> list[dict]:
    """Một identity Shop chỉ một dòng. Giá trị dropdown là identity_id, không nhân theo tài khoản."""
    options = []
    seen: set[str] = set()
    for row in rows:
        if row.get("identity_type") not in ("TT_USER", "BC_AUTH_TT"):
            continue
        identity_id = str(row.get("identity_id") or "")
        if not identity_id or identity_id in seen:
            continue
        seen.add(identity_id)
        label = str(row.get("display_name") or identity_id)
        account = str(row.get("advertiser_id") or "")
        if account:
            label = f"{label} · {account}"
        options.append({"id": identity_id, "name": label})
    return options


def _stamp_identity(row: dict, advertiser_id: str) -> dict:
    """Sandbox không gắn advertiser_id trên từng identity. Gán theo tài khoản vừa hỏi."""
    if not isinstance(row, dict):
        raise TikTokError("Phản hồi TikTok không đúng dạng.")
    stamped = dict(row)
    stamped["advertiser_id"] = str(stamped.get("advertiser_id") or advertiser_id)
    return stamped


def normalize_bc_item(row: dict) -> dict | None:
    """Nhận cả bc_info lồng nhau của v1.3 và bản phẳng. Bỏ item không có id."""
    if not isinstance(row, dict):
        return None
    info = row.get("bc_info") if isinstance(row.get("bc_info"), dict) else row
    bc_id = str(info.get("bc_id") or row.get("bc_id") or "").strip()
    if not bc_id:
        return None
    name = str(info.get("name") or info.get("bc_name") or row.get("name") or row.get("bc_name") or "")
    return {
        "bc_id": bc_id,
        "name": name,
        "bc_name": name,
        "status": str(info.get("status") or row.get("status") or ""),
        "type": str(info.get("type") or row.get("type") or ""),
        "currency": str(info.get("currency") or row.get("currency") or ""),
        "timezone": str(info.get("timezone") or row.get("timezone") or ""),
        "user_role": str(row.get("user_role") or info.get("user_role") or ""),
    }


def _response_rows(data, *keys: str, dicts: bool = False) -> list:
    """Chỉ nhận list thật. Chuỗi, dict, None hoặc thiếu data là lỗi đọc, không phải danh sách rỗng."""
    if not isinstance(data, dict):
        raise TikTokError("Phản hồi TikTok không đúng dạng.")
    for key in keys:
        if key not in data:
            continue
        rows = data[key]
        if not isinstance(rows, list):
            raise TikTokError("Phản hồi TikTok không đúng dạng.")
        if dicts and any(not isinstance(row, dict) for row in rows):
            raise TikTokError("Phản hồi TikTok không đúng dạng.")
        return rows
    raise TikTokError("Phản hồi TikTok không đúng dạng.")


def _page_done(row_count: int, page_size: int = 50) -> bool:
    """Trang đủ page_size thì đọc tiếp, kể cả khi total_page nói đã hết. Trang ngắn thì dừng."""
    return row_count < page_size


def _account_row(row: dict) -> dict:
    adv = str(row.get("advertiser_id") or "")
    return {
        "advertiser_id": adv,
        "bc_id": str(row.get("bc_id") or ""),
        "name": row.get("name") or adv,
        "status": row.get("status") or "",
        "currency": row.get("currency") or "",
        "balance": row.get("balance") if row.get("balance") is not None else 0,
    }


def _collect_bcs(api) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for page in range(1, 41):
        rows = _response_rows(api.bc_get(page=page, page_size=50), "list", dicts=True)
        added = 0
        for row in rows:
            item = normalize_bc_item(row)
            if not item or item["bc_id"] in seen:
                continue
            seen.add(item["bc_id"])
            found.append(item)
            added += 1
        if _page_done(len(rows)) or added == 0:
            break
    return found


def _collect_bc_pixels(api, bc_id: str) -> list[dict]:
    """Pixel thuộc Business Center (asset_type PIXEL). TKQC mới thường chưa được chia sẻ pixel nào, nên
    /pixel/list/ theo từng TKQC trả rỗng dù BC có pixel. Thiếu bước này thì ô «Một Pixel cho mọi TKQC» trống."""
    found: list[dict] = []
    seen: set[str] = set()
    for page in range(1, 21):
        rows = _response_rows(api.bc_asset_get(bc_id, "PIXEL", page=page), "list", dicts=True)
        added = 0
        for row in rows:
            pixel_id = str(row.get("pixel_id") or row.get("asset_id") or "").strip()
            if not pixel_id or pixel_id in seen:
                continue
            seen.add(pixel_id)
            added += 1
            item = {key: value for key, value in row.items() if key not in ("asset_id", "asset_name", "asset_type")}
            item["pixel_id"] = pixel_id
            if not item.get("pixel_code") and _looks_like_pixel_code(pixel_id):
                item["pixel_code"] = pixel_id
            item["name"] = str(row.get("name") or row.get("pixel_name") or row.get("asset_name") or pixel_id)
            item["bc_id"] = str(bc_id)
            item.setdefault("advertiser_id", "")
            item["source"] = "bc"
            found.append(item)
        if not added or len(rows) < 50:
            break
    return found


def _looks_like_pixel_code(value) -> bool:
    text = str(value or "").strip()
    return bool(text) and not text.isdigit()


def dedupe_pixels(rows: list[dict]) -> list[dict]:
    """Pixel của BC (/bc/asset/get/) có thể chỉ có mã chữ (pixel_code) làm ID; /pixel/list/ của TKQC trả ID số
    kèm pixel_code. Cùng một pixel thì giữ dòng ID số, gộp BC và các TKQC đã liên kết của dòng mã chữ vào đó."""
    by_code: dict[str, dict] = {}
    for row in rows:
        code = str(row.get("pixel_code") or "").strip()
        if code and not _looks_like_pixel_code(row.get("pixel_id")):
            by_code.setdefault(code, row)
    out: list[dict] = []
    for row in rows:
        pid = str(row.get("pixel_id") or "").strip()
        code = str(row.get("pixel_code") or "").strip() or (pid if _looks_like_pixel_code(pid) else "")
        real = by_code.get(code) if _looks_like_pixel_code(pid) else None
        if real is not None and real is not row:
            links = set(real.get("linked_advertiser_ids") or []) | set(row.get("linked_advertiser_ids") or [])
            if row.get("advertiser_id"):
                links.add(str(row["advertiser_id"]))
            real["linked_advertiser_ids"] = sorted(str(x) for x in links if str(x))
            if not real.get("bc_id") and row.get("bc_id"):
                real["bc_id"] = row["bc_id"]
            continue
        out.append(row)
    return out


def merge_pixel_rows(stored: list[dict], found: dict[str, dict]) -> list[dict]:
    """Gộp pixel vừa đọc vào pixel đã lưu, không làm mất TKQC đã liên kết (kể cả TKQC sở hữu cũ)."""
    merged = {str(row["pixel_id"]): row for row in stored}
    for pid, item in found.items():
        if not pid:
            continue
        old = merged.get(pid)
        if old:
            links = set(old.get("linked_advertiser_ids") or []) | set(item.get("linked_advertiser_ids") or [])
            for owner in (old.get("advertiser_id"), item.get("advertiser_id")):
                if owner:
                    links.add(str(owner))
            item = {**old, **{k: v for k, v in item.items() if v not in (None, "", [])}}
            item["linked_advertiser_ids"] = sorted(str(x) for x in links if str(x))
        merged[pid] = item
    return dedupe_pixels(list(merged.values()))


def _collect_assets(api, bc_id: str) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for page in range(1, 41):
        rows = _response_rows(api.bc_asset_get(bc_id, "ADVERTISER", page=page), "list", dicts=True)
        added = 0
        for row in rows:
            asset_id = str(row.get("asset_id") or row.get("advertiser_id") or "").strip()
            if not asset_id or asset_id in seen:
                continue
            seen.add(asset_id)
            added += 1
            found.append(
                {
                    "advertiser_id": asset_id,
                    "bc_id": str(bc_id),
                    "name": str(row.get("asset_name") or row.get("name") or row.get("advertiser_name") or ""),
                    "status": str(row.get("status") or ""),
                    "currency": str(row.get("currency") or ""),
                    "balance": row.get("balance") or 0,
                    "owner_bc_id": str(row.get("owner_bc_id") or ""),
                    "advertiser_role": str(row.get("advertiser_role") or row.get("role") or ""),
                }
            )
        if _page_done(len(rows)) or added == 0:
            break
    return found


def _token_advertiser_ids(store: Storage, mode: str | None) -> list[str]:
    raw = (store.token_meta(mode).get("advertiser_ids") or [])
    ids: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in ids:
            ids.append(text)
    return ids


def _fill_advertiser_info(api, accounts: dict[str, dict], synced_bc_ids: set[str], warnings: list[str], secrets: tuple[str, ...] = (), checked: dict | None = None, unread: list | None = None, authorized: set[str] | None = None) -> tuple[int, int]:
    """Đọc /advertiser/info theo lô 100.

    Lỗi thật 28/11 (khách BC 1018 TKQC): TikTok từ chối CẢ LÔ khi trong lô có một TK chưa cấp quyền cho app,
    nên toàn bộ 1018 TK hiện «?». Giờ: TK đã cấp quyền (theo token) đọc trước; lô bị từ chối vì quyền thì chia đôi
    đọc tiếp; TK chưa cấp quyền ghi rõ ADFLOW_NO_ACCESS («Chưa cấp quyền») thay vì để trống.
    """
    import accstatus

    ids = list(accounts)
    # TK đã cấp quyền và chưa cấp quyền không chung lô: một TK chưa cấp quyền làm hỏng cả lô.
    groups = [[adv for adv in ids if adv in authorized], [adv for adv in ids if adv not in authorized]] if authorized else [ids]
    queue = [group[start:start + 100] for group in groups for start in range(0, len(group), 100)]
    batches = 0
    failures = 0
    no_access: list[str] = []
    split_budget = 300  # quyền thiếu toàn bộ (token thiếu scope) thì không chia nhỏ mãi, báo lỗi như cũ
    while queue:
        chunk = queue.pop(0)
        batches += 1
        try:
            payload = api.advertiser_info(chunk)
            info_rows = _response_rows(payload, "list", dicts=True)
        except TikTokError as exc:
            if _error_kind(exc) == "permission" and split_budget > 0:
                if authorized and not (set(chunk) & authorized):
                    no_access.extend(chunk)
                    continue
                if len(chunk) > 1:
                    split_budget -= 1
                    half = len(chunk) // 2
                    queue[:0] = [chunk[:half], chunk[half:]]
                    continue
                no_access.extend(chunk)
                continue
            failures += 1
            labels = []
            for adv in chunk:
                known = accounts.get(adv) or {}
                labels.append(f"{known.get('name') or adv} ({adv})")
            notice = _friendly_notice(exc, "info", labels)
            detail = notice or _sync_error_text(exc, *secrets)
            _warn_section(warnings, f"Không đọc được chi tiết {len(chunk)} tài khoản. {detail}", *secrets)
            if unread is not None:
                unread.extend(chunk)
            continue
        by_id = {
            str(row.get("advertiser_id")): row
            for row in info_rows
            if isinstance(row, dict) and row.get("advertiser_id")
        }
        for adv in chunk:
            extra = by_id.get(adv) or {}
            row = accounts[adv]
            row["name"] = extra.get("name") or extra.get("advertiser_name") or row.get("name") or adv
            row["status"] = extra.get("status") or row.get("status") or ""
            if checked is not None and extra.get("status"):
                checked[adv] = str(extra.get("status"))
            row["currency"] = extra.get("currency") or row.get("currency") or ""
            if extra.get("balance") is not None:
                row["balance"] = extra.get("balance")
            elif row.get("balance") is None:
                row["balance"] = 0
            owner = str(extra.get("owner_bc_id") or row.get("owner_bc_id") or "")
            if owner:
                row["owner_bc_id"] = owner
            if not row.get("bc_id") and owner and owner in synced_bc_ids:
                row["bc_id"] = owner
    for adv in no_access:
        row = accounts[adv]
        row["status"] = accstatus.NO_ACCESS_CODE
        if checked is not None:
            checked[adv] = accstatus.NO_ACCESS_CODE
    if no_access:
        warnings.append(
            f"{len(no_access)} tài khoản trong Business Center chưa cấp quyền cho AdFlow nên không đọc được trạng thái, "
            "tiền tệ, số dư. Muốn dùng: bấm Kết nối TikTok lại và tick chọn tất cả tài khoản trên trang TikTok."
        )
    return batches, failures


def _sync_secrets(api, store) -> tuple[str, ...]:
    """Token và app secret đang lưu. Chỉ để xoá khỏi câu lỗi, không đưa ra UI."""
    found: list[str] = []

    def add(value: str) -> None:
        if value and len(value) >= 6 and value not in found:
            found.append(value)

    add(getattr(api, "access_token", "") or "")
    if store is not None:
        add(store.read_token() or "")
        add(store.read_token("sandbox") or "")
        add(store.get_secret_setting("app_secret") or "")
    return tuple(found)


def _sync_error_text(exc: BaseException, *secrets: str) -> str:
    """Chỉ mã, message và request_id. Không URL, query, header hay access_token."""
    if isinstance(exc, TikTokError):
        parts = []
        if exc.code not in (None, ""):
            parts.append(f"mã {exc.code}")
        message = _redact_secrets(str(exc), *secrets)
        if message:
            parts.append(message)
        if exc.request_id:
            parts.append("request_id=" + _redact_secrets(str(exc.request_id), *secrets))
        return " ".join(parts).strip()
    return _redact_secrets(str(exc), *secrets)


_TOKEN_CODES = {"40102", "40104", "40105", "40115"}
_APP_THROTTLE_CODES = {"40100", "40016"}
_ACCOUNT_THROTTLE_CODES = {"40133"}


def _error_kind(exc: BaseException) -> str:
    """permission: nhờ cấp Admin. token: kết nối lại. 40100/40016 là giới hạn app, không phải token hỏng."""
    if not isinstance(exc, TikTokError):
        return ""
    code = str(getattr(exc, "code", "") or "")
    text = str(exc).lower()
    if code in _APP_THROTTLE_CODES:
        return "app_throttle"
    if code in _ACCOUNT_THROTTLE_CODES:
        return "account_throttle"
    if code in _TOKEN_CODES or any(phrase in text for phrase in ("access token", "invalid token", "token is invalid", "token expired", "revoked")):
        return "token"
    if code == "40001" or any(word in text for word in ("permission", "no permission", "scope", "access denied", "unauthorized", "not authorized")):
        return "permission"
    return ""


def _support_line(exc: TikTokError) -> str:
    bits = []
    if exc.code not in (None, ""):
        bits.append(str(exc.code))
    if exc.request_id:
        bits.append("request_id=" + _redact_secrets(str(exc.request_id)))
    if not bits:
        return ""
    return "Mã hỗ trợ: " + " · ".join(bits)


def _bc_label(bc: dict) -> str:
    name = str(bc.get("name") or bc.get("bc_name") or bc.get("bc_id") or "")
    bc_id = str(bc.get("bc_id") or "")
    if name and name != bc_id:
        return f"{name} ({bc_id})"
    return bc_id or name


def _section_lead(kind: str, labels: list[str]) -> str:
    joined = ", ".join(label for label in labels if label)
    if kind == "members":
        return f"Không đọc được thành viên của Business Center {joined}."
    if kind == "assets":
        return f"Không đọc được tài khoản của Business Center {joined}."
    if kind == "bcs":
        return "Không đọc được Business Center."
    if kind == "info":
        return f"Không đọc được chi tiết tài khoản {joined}."
    return f"Không đọc được pixel hoặc danh tính của {joined}."


def _token_text(kind: str, labels: list[str]) -> str:
    return (
        _section_lead(kind, labels)
        + " Token TikTok không dùng được hoặc không đúng môi trường. Hãy bấm Kết nối lại TikTok."
    )


def _permission_text(kind: str, labels: list[str]) -> str:
    joined = ", ".join(label for label in labels if label)
    if kind == "members":
        return (
            f"Không đọc được thành viên của Business Center {joined}. "
            "Tài khoản TikTok đang kết nối chưa có quyền Admin ở Business Center này, "
            "nên không có quyền xem thành viên. "
            "Hãy nhờ chủ Business Center cấp quyền Admin, rồi bấm Kết nối lại TikTok."
        )
    if kind == "assets":
        return (
            f"Không đọc được tài khoản của Business Center {joined}. "
            "Tài khoản TikTok đang kết nối chưa có quyền Admin ở Business Center này. "
            "Hãy nhờ chủ Business Center cấp quyền Admin hoặc gán tài khoản quảng cáo, "
            "rồi bấm Kết nối lại TikTok và tick các tài khoản."
        )
    if kind == "bcs":
        return (
            "Không đọc được Business Center. "
            "Tài khoản TikTok đang kết nối chưa có quyền xem danh sách Business Center. "
            "Hãy nhờ chủ Business Center cấp quyền Admin, rồi bấm Kết nối lại TikTok và tick các tài khoản."
        )
    if kind == "info":
        return (
            f"Không đọc được chi tiết tài khoản {joined}. "
            "Tài khoản TikTok đang kết nối chưa có quyền đọc các tài khoản này. "
            "Hãy nhờ chủ Business Center gán tài khoản quảng cáo, rồi bấm Kết nối lại TikTok và tick các tài khoản."
        )
    return (
        f"Không đọc được pixel hoặc danh tính của {joined}. "
        "Tài khoản TikTok đang kết nối chưa có quyền trên tài khoản này. "
        "Hãy nhờ chủ Business Center cấp quyền hoặc gán tài khoản quảng cáo, "
        "rồi bấm Kết nối lại TikTok và tick các tài khoản."
    )


def _warn_grouped(warnings: list[str], section: str, pairs: list[tuple[dict, TikTokError]], secrets: tuple[str, ...]) -> None:
    if not pairs:
        return
    labels = [_bc_label(bc) for bc, _exc in pairs]
    text = _friendly_notice(pairs[0][1], section, labels)
    extra = " ".join(_support_line(exc) for _bc, exc in pairs[1:] if _support_line(exc))
    if extra:
        text = f"{text} {extra}"
    _warn_section(warnings, text, *secrets)


def _friendly_notice(exc: TikTokError, section: str, labels: list[str]) -> str:
    kind = _error_kind(exc)
    if kind == "permission":
        body = _permission_text(section, labels)
    elif kind == "token":
        body = _token_text(section, labels)
    elif kind == "app_throttle":
        body = "TikTok đang giới hạn tốc độ của app, thử lại sau 5 phút"
    elif kind == "account_throttle":
        body = "TikTok đang giới hạn tốc độ theo tài khoản quảng cáo này. Hãy giảm số lần gọi của tài khoản rồi thử lại."
    else:
        return ""
    support = _support_line(exc)
    return body + (" " + support if support else "")


def _memberships(row: dict) -> list[str]:
    found = [str(item) for item in (row.get("bc_ids") or []) if str(item)]
    if found:
        return found
    one = str(row.get("bc_id") or "")
    return [one] if one else []


def _warn_section(warnings: list[str], text: str, *secrets: str) -> None:
    safe = _redact_secrets(text, *secrets)
    warnings.append(safe)
    _log.warning("%s", safe)


def _fail_section(warnings: list[str], label: str, exc: Exception, *secrets: str) -> None:
    """Ghi traceback của replace_*. Đổi message trước khi log để không dính token."""
    safe = _redact_secrets(f"{type(exc).__name__}: {exc}", *secrets)
    try:
        exc.args = (safe,)
    except Exception:
        pass
    _log.exception("%s: %s", label, safe)
    warnings.append(f"{label}. {safe}")


def _collect_members(api, bc_id: str) -> list[dict]:
    """Danh sách thành viên. Payload sai kiểu thì ném TikTokError để giữ bản cũ."""
    found: list[dict] = []
    seen: set[str] = set()
    for page in range(1, 41):
        data = api.bc_member_get(bc_id, page=page, page_size=20)
        rows = _response_rows(data, "list")
        usable = [row for row in rows if isinstance(row, dict)]
        if rows and not usable:
            raise TikTokError("Phản hồi TikTok không đúng dạng.")
        added = 0
        for row in usable:
            key = str(row.get("user_id") or row.get("user_email") or row.get("email") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            found.append(row)
            added += 1
        if _page_done(len(rows), 20) or added == 0:
            break
    return found


def sync_catalog(api, store: Storage) -> list[str]:
    """Đồng bộ BC và tài khoản. Mọi request là GET. Lỗi một BC hoặc một lô chi tiết không xoá phần còn lại."""
    warnings: list[str] = []
    secrets = _sync_secrets(api, store)
    try:
        bcs = _collect_bcs(api)
    except TikTokError as exc:
        notice = _friendly_notice(exc, "bcs", [])
        detail = notice or ("Không đọc được Business Center. " + _sync_error_text(exc, *secrets))
        _warn_section(warnings, detail, *secrets)
        bcs = None
    # Lấy Pixel cấp BC TRƯỚC khi đọc hàng trăm TKQC và lưu ngay: kể cả khi bước sau chạy lâu hay bị ngắt,
    # ô Pixel của mẫu đã có dữ liệu.
    early_bc_pixels: dict[str, list[dict]] = {}
    for bc in bcs or []:
        try:
            early_bc_pixels[str(bc["bc_id"])] = _collect_bc_pixels(api, str(bc["bc_id"]))
        except TikTokError:
            continue  # báo lỗi ở bước gộp cuối (gọi lại một lần nữa)
    if any(early_bc_pixels.values()):
        try:
            current = {str(row["pixel_id"]): row for row in store.list_pixels()}
            for items in early_bc_pixels.values():
                for item in items:
                    current.setdefault(item["pixel_id"], item)
            store.replace_pixels(list(current.values()))
        except Exception as exc:
            _fail_section(warnings, "Không ghi được Pixel của Business Center", exc, *secrets)
    accounts: dict[str, dict] = {}
    if bcs is None:
        synced = {str(row["bc_id"]) for row in store.list_bcs() if row.get("bc_id")}
        for row in store.list_accounts():
            adv = str(row.get("advertiser_id") or "")
            if not adv:
                continue
            accounts[adv] = {
                "advertiser_id": adv,
                "bc_id": str(row.get("bc_id") or ""),
                "name": row.get("name") or adv,
                "status": row.get("status") or "",
                "currency": row.get("currency") or "",
                "balance": row.get("balance") if row.get("balance") is not None else 0,
            }
    else:
        synced = {row["bc_id"] for row in bcs}
        link_plan: dict[str, list[dict] | None] = {}
        asset_denied: list[tuple[dict, TikTokError]] = []
        asset_token: list[tuple[dict, TikTokError]] = []
        saved_accounts = store.list_accounts()
        for bc in bcs:
            try:
                assets = _collect_assets(api, bc["bc_id"])
            except TikTokError as exc:
                if _error_kind(exc) == "permission":
                    asset_denied.append((bc, exc))
                elif _error_kind(exc) == "token":
                    asset_token.append((bc, exc))
                else:
                    detail = _sync_error_text(exc, *secrets)
                    _warn_section(
                        warnings,
                        f"Không đọc được tài khoản của Business Center {_bc_label(bc)}. {detail}",
                        *secrets,
                    )
                link_plan[bc["bc_id"]] = None
                for row in saved_accounts:
                    if str(bc["bc_id"]) not in _memberships(row):
                        continue
                    adv = str(row.get("advertiser_id") or "")
                    if adv:
                        accounts.setdefault(adv, _account_row(row))
                continue
            link_plan[bc["bc_id"]] = [
                {"advertiser_id": asset["advertiser_id"], "advertiser_role": asset.get("advertiser_role") or ""}
                for asset in assets
            ]
            for asset in assets:
                current = accounts.get(asset["advertiser_id"])
                if current is None:
                    accounts[asset["advertiser_id"]] = asset
                    continue
                if not current.get("bc_id"):
                    current["bc_id"] = asset["bc_id"]
                for key in ("name", "status", "currency"):
                    if not current.get(key) and asset.get(key):
                        current[key] = asset[key]
        _warn_grouped(warnings, "assets", asset_denied, secrets)
        _warn_grouped(warnings, "assets", asset_token, secrets)
    slot = "sandbox" if getattr(api, "mode", "") == "sandbox" else None
    existing = {str(row["advertiser_id"]): row for row in store.list_accounts()}
    for adv in _token_advertiser_ids(store, slot):
        prior = existing.get(adv) or {}
        accounts.setdefault(
            adv,
            {
                "advertiser_id": adv,
                "bc_id": str(prior.get("bc_id") or ""),
                "name": prior.get("name") or adv,
                "status": prior.get("status") or "",
                "currency": prior.get("currency") or "",
                "balance": prior.get("balance") if prior.get("balance") is not None else 0,
            },
        )
    status_checked: dict[str, str] = {}
    status_unread: list[str] = []
    authorized = set(_token_advertiser_ids(store, slot))
    batches, failures = _fill_advertiser_info(api, accounts, synced, warnings, secrets, status_checked, status_unread, authorized)
    if bcs is None and failures == batches:
        detail = next((item for item in warnings if item), "")
        raise TikTokError(detail or "Không kết nối được TikTok API.")
    if bcs is not None:
        try:
            store.replace_bcs(bcs)
        except Exception as exc:
            _fail_section(warnings, "Không ghi được Business Center", exc, *secrets)
    rows = list(accounts.values())
    try:
        store.replace_accounts(rows)
    except Exception as exc:
        _fail_section(warnings, "Không ghi được tài khoản quảng cáo", exc, *secrets)
    else:
        # QL-32: ghi thời điểm đọc trạng thái. Lô lỗi giữ trạng thái cũ và bị đánh dấu «cũ».
        try:
            from bulkedit import _utc_now as _status_now

            if status_checked:
                store.update_account_status(status_checked, _status_now())
            if status_unread:
                store.mark_account_status_error(status_unread, "Lần đồng bộ gần nhất không đọc được trạng thái.")
        except Exception:
            pass
        if bcs is not None:
            try:
                store.apply_bc_links(link_plan, {str(bc["bc_id"]) for bc in bcs})
            except Exception as exc:
                _fail_section(warnings, "Không ghi được liên kết Business Center", exc, *secrets)
    old_pixels = store.list_pixels()
    old_identities = store.list_identities()
    pixels = []
    identities = []
    catalog_gap = False
    catalog_notes: list[str] = []
    # Đọc Pixel/danh tính từng TKQC song song (8 luồng, bộ giới hạn tốc độ của TikTokAPI vẫn áp dụng),
    # TKQC đang hoạt động trước. BC hàng trăm TKQC trước đây chạy tuần tự hơn 10 phút.
    import accstatus
    from concurrent.futures import ThreadPoolExecutor

    ordered = sorted(rows, key=lambda row: 0 if accstatus.is_active(row.get("status")) else 1)

    def _fetch(adv: str):
        out = {}
        try:
            out["pixels"] = _response_rows(api.pixel_list(adv), "pixels", "list", dicts=True)
        except TikTokError as exc:
            out["pixel_error"] = exc
        try:
            out["identities"] = _response_rows(api.identity_get(adv), "identity_list", "list", dicts=True)
        except TikTokError as exc:
            out["identity_error"] = exc
        return out

    with ThreadPoolExecutor(max_workers=8) as pool:
        fetched = dict(zip([str(row["advertiser_id"]) for row in ordered], pool.map(_fetch, [str(row["advertiser_id"]) for row in ordered])))
    for account in ordered:
        adv = str(account["advertiser_id"])
        got = fetched.get(adv) or {}
        try:
            if "pixel_error" in got:
                raise got["pixel_error"]
            pixel_rows = got.get("pixels") or []
            for pixel in pixel_rows:
                if not isinstance(pixel, dict):
                    continue
                item = dict(pixel)
                item["bc_id"] = account["bc_id"]
                item["advertiser_id"] = adv
                pixels.append(item)
        except TikTokError as exc:
            catalog_gap = True
            label = f"{account.get('name') or adv} ({adv})"
            notice = _friendly_notice(exc, "catalog", [label])
            catalog_notes.append(notice or f"{label}: " + _sync_error_text(exc, *secrets))
            for old in old_pixels:
                linked = {str(item) for item in (old.get("linked_advertiser_ids") or [])}
                if str(old.get("advertiser_id") or "") == adv or adv in linked:
                    pixels.append(old)
        try:
            if "identity_error" in got:
                raise got["identity_error"]
            for row in got.get("identities") or []:
                identities.append(_stamp_identity(row, adv))
        except TikTokError as exc:
            catalog_gap = True
            label = f"{account.get('name') or adv} ({adv})"
            notice = _friendly_notice(exc, "catalog", [label])
            catalog_notes.append(notice or f"{label}: " + _sync_error_text(exc, *secrets))
            for old in old_identities:
                if str(old.get("advertiser_id") or "") == adv:
                    identities.append(old)
    have = {str(item.get("pixel_id") or "") for item in pixels}
    for bc in bcs or []:
        try:
            got_bc = early_bc_pixels.get(str(bc["bc_id"]))
            for item in (got_bc if got_bc is not None else _collect_bc_pixels(api, str(bc["bc_id"]))):
                if item["pixel_id"] in have:
                    continue
                have.add(item["pixel_id"])
                pixels.append(item)
        except TikTokError as exc:
            # Báo cả lỗi quyền: im lặng ở đây là lý do ô Pixel trống mà không ai biết vì sao.
            _warn_section(
                warnings,
                f"Không đọc được Pixel của Business Center {_bc_label(bc)}. {_sync_error_text(exc, *secrets)}",
                *secrets,
            )
            for old in old_pixels:
                if (
                    not old.get("advertiser_id")
                    and str(old.get("bc_id") or "") == str(bc["bc_id"])
                    and str(old.get("pixel_id")) not in have
                ):
                    have.add(str(old.get("pixel_id")))
                    pixels.append(old)
    if not pixels and rows:
        _warn_section(
            warnings,
            f"Không tìm thấy Pixel nào ở {len(rows)} tài khoản quảng cáo và {len(bcs or [])} Business Center. "
            "Kiểm tra Events Manager: Pixel phải thuộc Business Center này hoặc thuộc một TKQC trong danh sách.",
            *secrets,
        )
    if catalog_gap:
        shown = catalog_notes if len(catalog_notes) <= 8 else catalog_notes[:3]
        extra = f" (+{len(catalog_notes) - 3} lỗi nữa)" if len(catalog_notes) > 8 else ""
        _warn_section(
            warnings,
            f"Không đọc được pixel hoặc danh tính của {len(catalog_notes)} tài khoản. {' '.join(shown)}{extra}",
            *secrets,
        )
    try:
        store.replace_pixels(dedupe_pixels(pixels))
    except Exception as exc:
        _fail_section(warnings, "Không ghi được pixel", exc, *secrets)
    try:
        store.replace_identities(identities)
    except Exception as exc:
        _fail_section(warnings, "Không ghi được danh tính", exc, *secrets)
    member_denied: list[tuple[dict, TikTokError]] = []
    member_token: list[tuple[dict, TikTokError]] = []
    for bc in bcs or []:
        try:
            store.replace_members(bc["bc_id"], _collect_members(api, bc["bc_id"]))
        except Exception as exc:
            kind = _error_kind(exc) if isinstance(exc, TikTokError) else ""
            if kind == "permission":
                member_denied.append((bc, exc))
            elif kind == "token":
                member_token.append((bc, exc))
            elif isinstance(exc, TikTokError):
                detail = _sync_error_text(exc, *secrets)
                _warn_section(warnings, f"Không đọc được thành viên của Business Center {_bc_label(bc)}. {detail}", *secrets)
            else:
                _fail_section(warnings, f"Không ghi được thành viên của BC {bc['bc_id']}", exc, *secrets)
    _warn_grouped(warnings, "members", member_denied, secrets)
    _warn_grouped(warnings, "members", member_token, secrets)
    return warnings


def load_minimums(store=None) -> dict:
    """Ngưỡng ngày. Hành vi cũ: thiếu JSON hoặc sai kiểu thì trả mặc định."""
    base = {
        "campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 500000},
        "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200000},
    }
    if store is None:
        return base
    raw = store.get_setting("budget_minimums")
    if not raw:
        return base
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return base
    if "campaign_daily" not in data or "adgroup_daily" not in data:
        return base
    for level in base:
        for currency, value in base[level].items():
            try:
                data[level][currency] = float(data[level].get(currency, value) or 0)
            except (TypeError, ValueError, AttributeError):
                data[level][currency] = value
    return data


def seed_mock_connection(app: Flask) -> None:
    ext = app.extensions["adflow"]
    store: Storage = ext["store"]
    config = ext["config"]
    if store.read_token():
        # Máy chủ giả lập giữ token trong bộ nhớ: mở lại app là token cũ hết hạn (40105) và mọi thao tác
        # ở MOCK đều lỗi «Access-Token không hợp lệ». Thử một lệnh đọc; token cũ hỏng thì lấy token mới.
        if config.mode != "mock":
            return
        try:
            TikTokAPI(config.api_base, store.read_token(), file_base=config.file_base, mode=config.mode).bc_get(1, 1)
            return
        except TikTokError as exc:
            if exc.code != 40105:
                return
    app_id, secret = config.app_id or "mock-app", config.app_secret or store.get_secret_setting("app_secret") or "mock-secret"
    if not store.get_setting("app_id"):
        store.set_setting("app_id", app_id)
        store.set_secret_setting("app_secret", secret)
    data = TikTokAPI(config.api_base).exchange_token(app_id, secret, "bootstrap")
    store.save_token(data["access_token"], data.get("advertiser_ids") or [])
    api = TikTokAPI(config.api_base, store.read_token(), file_base=config.file_base, mode=config.mode)
    sync_catalog(api, store)


def run_monitor_cycle(app: Flask, actor: str = "scheduler") -> list[dict]:
    ext = app.extensions["adflow"]
    store: Storage = ext["store"]
    config = ext["config"]
    lic = _verify_license(
        store.read_license_token(),
        ext["public_key"],
        mode=config.mode,
        installation_id=store.installation_id(),
        require_installation_id=config.mode != "mock",
    )
    if not lic.allows("monitor"):
        return []
    slot = "sandbox" if config.mode == "sandbox" else "live"
    token = store.read_token(slot)
    owned = store.token_meta(slot).get("token_mode")
    if not token or (config.mode in ("sandbox", "live") and owned != slot):
        return []
    api = TikTokAPI(config.api_base, token, file_base=config.file_base, mode=config.mode)
    caps = monitor_mod.load_caps(store)
    emergency = store.get_setting("monitor_emergency") == "1"
    actions_10 = store.recent_action_count(600)
    changed = store.budget_change_pct_24h()
    provider = monitor_mod.provider_from_env()
    results = []
    accounts = store.list_accounts()
    for rule in store.list_rules():
        if not rule["enabled"]:
            continue
        targets = [rule["advertiser_id"]] if rule["advertiser_id"] else [row["advertiser_id"] for row in accounts]
        for advertiser_id in targets:
            if not advertiser_id:
                continue
            try:
                report = api.report_integrated(advertiser_id)
            except Exception as exc:
                detail = _safe_detail(exc, token)
                _log.error("monitor report failed: %s", detail)
                store.audit("monitor_failed", f"{advertiser_id}: {detail}"[:500], actor, "")
                continue
            metrics = (report.get("list") or [{}])[0].get("metrics") or {}
            metrics["roas"] = metrics.get("complete_payment_roas") or metrics.get("roas") or 0
            decision = monitor_mod.evaluate_rule(
                rule,
                metrics,
                caps,
                emergency=emergency,
                actions_10m=actions_10,
                changed_24h=changed,
            )
            if not decision["fire"]:
                continue
            summary = {
                "advertiser_id": advertiser_id,
                "rule": rule["name"],
                "spend": metrics.get("spend"),
                "prev_spend": metrics.get("prev_spend"),
                "cpa": metrics.get("cpa"),
                "roas": metrics.get("roas"),
                "action": rule["action"],
                "percent": decision["percent"],
            }
            try:
                diagnosis = provider.diagnose(summary)
            except Exception:
                diagnosis = monitor_mod.RuleTextProvider().diagnose(summary)
            action_id = store.add_action(
                {
                    "rule_id": rule["id"],
                    "advertiser_id": advertiser_id,
                    "status": decision["status"],
                    "mode": rule["mode"],
                    "summary": decision["reason"],
                    "diagnosis": diagnosis,
                    "payload": {"percent": decision["percent"], "action": rule["action"], "metrics": summary},
                }
            )
            if decision["execute"] and rule.get("action") == "notify_only":
                delivered = False
                send_error = ""
                try:
                    sent = monitor_mod.send_telegram_message(
                        env("ADFLOW_TELEGRAM_BOT_TOKEN", ""),
                        env("ADFLOW_TELEGRAM_CHAT_ID", ""),
                        diagnosis,
                        api_base=telegram_api_base(),
                    )
                    delivered = not sent.get("skipped")
                    if delivered:
                        store.set_setting("telegram_last_error", "")
                except Exception as exc:
                    delivered = False
                    send_error = report_telegram_failure(store, exc)
                note = "Đã gửi thông báo." if delivered else (send_error or "Chỉ thông báo, không đổi quảng cáo.")
                store.update_action(action_id, "notified", note)
                store.audit("ai_action", f"{action_id} notified", actor, "")
                results.append({"id": action_id, "status": "notified"})
                continue
            if decision["execute"]:
                try:
                    note = _execute(api, advertiser_id, rule, decision["percent"], store=store, actor=actor)
                except TikTokError as exc:
                    store.update_action(action_id, "failed", redact(str(exc)))
                    store.audit("ai_action", f"{action_id} failed {exc}", actor, "")
                    results.append({"id": action_id, "status": "failed"})
                    continue
                if note:
                    store.update_action(action_id, "failed", note)
                    store.audit("ai_action", f"{action_id} failed {note}", actor, "")
                    results.append({"id": action_id, "status": "failed"})
                    continue
                store.audit("ai_action", f"{action_id} executed {rule['action']}", actor, "")
                if rule["action"] in ("decrease_budget", "increase_budget"):
                    changed += decision["percent"]
                actions_10 += 1
            elif decision["status"] == "pending":
                try:
                    sent = monitor_mod.notify_telegram(
                        env("ADFLOW_TELEGRAM_BOT_TOKEN", ""),
                        env("ADFLOW_TELEGRAM_CHAT_ID", ""),
                        diagnosis,
                        action_id,
                        api_base=telegram_api_base(),
                    )
                    if isinstance(sent, dict) and not sent.get("skipped"):
                        store.set_setting("telegram_last_error", "")
                except Exception as exc:
                    report_telegram_failure(store, exc)
            results.append({"id": action_id, "status": decision["status"]})
    return results


def _campaign_rows(api: TikTokAPI, advertiser_id: str) -> list[dict]:
    data = api.campaign_get(advertiser_id)
    return [row for row in (data.get("list") or []) if row.get("campaign_id")]


def _pause_campaigns(api: TikTokAPI, advertiser_id: str, rows: list[dict] | None = None, store: Storage | None = None, source: str = "monitor", actor: str = "system") -> list[str]:
    """Tạm dừng từng batch. Batch Smart+ lỗi không chặn batch thường, và ngược lại."""
    rows = _campaign_rows(api, advertiser_id) if rows is None else rows
    plain: list[str] = []
    smart: list[str] = []
    for row in rows:
        campaign_id = str(row.get("campaign_id") or "")
        if not campaign_id:
            continue
        if is_smart_plus_campaign(row):
            smart.append(campaign_id)
        else:
            plain.append(campaign_id)
    errors: list[str] = []
    import money_gateway
    from appconfig import effective_mode
    from tiktok_api import TikTokPartial, confirmed_ids

    def _record_pause(batch: list[str], missed: set[str], pause_source: str, pause_actor: str) -> None:
        if store is None or pause_source == "monitor":
            return
        mode_name = effective_mode()
        for campaign_id in batch:
            bad = campaign_id in missed
            store.log_change(
                actor=pause_actor,
                source=pause_source,
                mode=mode_name,
                advertiser_id=advertiser_id,
                level="campaign",
                object_id=campaign_id,
                field="operation_status",
                old_value="ENABLE",
                new_value="DISABLE",
                outcome="ambiguous" if bad else "success",
                tiktok_message=f"chưa tắt được {campaign_id}" if bad else "",
            )

    def _one(batch: list[str], mode: str, label: str) -> None:
        try:
            data = money_gateway.send_status(
                api, advertiser_id, "campaign", batch, "DISABLE", mode,
                money_gateway.Intent(store=store, kind="disable", advertiser_id=advertiser_id, level="campaign", source=source, actor=actor),
            )
        except TikTokPartial as exc:
            data = exc.data
        except (TikTokError, money_gateway.MoneyRefused) as exc:
            errors.append(redact(f"{label}: {exc}"))
            for campaign_id in batch:
                errors.append(f"chưa tắt được {campaign_id}")
            _record_pause(batch, set(), source, actor)
            return
        payload = data if isinstance(data, dict) else {}
        missed = []
        if "campaign_ids" in payload or "campaign_list" in payload:
            confirmed = set(confirmed_ids("campaign", payload))
            for campaign_id in batch:
                if campaign_id not in confirmed:
                    errors.append(f"chưa tắt được {campaign_id}")
                    missed.append(campaign_id)
        _record_pause(batch, set(missed), source, actor)

    for start in range(0, len(plain), 20):
        _one(plain[start : start + 20], "", "campaign")
    for start in range(0, len(smart), 20):
        _one(smart[start : start + 20], "smart_plus", "smart_plus")
    return errors


def _execute(api: TikTokAPI, advertiser_id: str, rule: dict, percent: float, store: Storage | None = None, actor: str = "scheduler") -> str:
    """Trả về chuỗi lỗi khi không làm gì. Chuỗi rỗng nghĩa là đã gọi API."""
    from appconfig import effective_mode
    from guard import check_budget, load_guard
    from tiktok_api import DAILY_BUDGET_MODES

    action = rule.get("action")
    mode = effective_mode()
    if action == "pause_campaign":
        rows = _campaign_rows(api, advertiser_id)
        if not rows:
            return "Không có chiến dịch để tạm dừng."
        errors = _pause_campaigns(api, advertiser_id, rows, store)
        if store:
            for row in rows:
                store.log_change(
                    actor=actor,
                    source="monitor",
                    mode=mode,
                    advertiser_id=advertiser_id,
                    level="campaign",
                    object_id=str(row.get("campaign_id") or ""),
                    field="operation_status",
                    old_value="ENABLE",
                    new_value="DISABLE",
                    outcome="error" if errors else "success",
                    tiktok_message="; ".join(errors),
                    request_id=api.last_request_id or "",
                )
        return "; ".join(errors)
    if action in ("decrease_budget", "increase_budget"):
        groups = api.adgroup_get(advertiser_id).get("list") or []
        factor = (100 - percent) / 100 if action == "decrease_budget" else (100 + percent) / 100
        from guard import currency_block

        account = None
        if store:
            account = next((row for row in store.list_accounts() if str(row.get("advertiser_id")) == str(advertiser_id)), None)
        currency = str((account or {}).get("currency") or "")
        blocked_currency = currency_block(advertiser_id, currency)
        if blocked_currency:
            return blocked_currency
        config = load_guard(store)
        if config is None:
            return "Không tải được Budget Guard. Không gửi ngân sách."
        sent = 0
        notes: list[str] = []
        for group in groups:
            adgroup_id = str(group.get("adgroup_id") or "")
            budget_mode = str(group.get("budget_mode") or "")
            from tiktok_api import effective_budget

            current = effective_budget(group)
            if not adgroup_id or current is None or current <= 0:
                continue
            if not budget_mode:
                notes.append("Không đọc được budget_mode của nhóm quảng cáo.")
                continue
            new_budget = round(current * factor, 2)
            if budget_mode == "BUDGET_MODE_INFINITE":
                notes.append("Ngân sách không giới hạn, không sửa.")
                continue
            import money_gateway

            try:
                money_gateway.call(
                    api,
                    "adgroup_budgets_update",
                    advertiser_id,
                    budget_mode,
                    [{"adgroup_id": adgroup_id, "budget": new_budget}],
                    intent=money_gateway.Intent(
                        store=store,
                        kind="budget",
                        advertiser_id=advertiser_id,
                        level="adgroup",
                        object_id=adgroup_id,
                        field="budget",
                        currency=currency,
                        new_amount=new_budget,
                        old_amount=current,
                        budget_mode=budget_mode,
                        actor=actor,
                        source="monitor",
                        user_confirmed=False,
                    ),
                )
            except money_gateway.MoneyRefused as exc:
                notes.append(str(exc))
                continue
            except TikTokError as exc:
                if store:
                    store.log_change(
                        actor=actor,
                        source="monitor",
                        mode=mode,
                        advertiser_id=advertiser_id,
                        level="adgroup",
                        object_id=adgroup_id,
                        field="budget",
                        currency=currency,
                        old_value=current,
                        new_value=new_budget,
                        outcome="ambiguous" if exc.ambiguous else "error",
                        tiktok_code="" if exc.code is None else str(exc.code),
                        tiktok_message=str(exc),
                        request_id=exc.request_id or "",
                    )
                notes.append(redact(str(exc)))
                continue
            sent += 1
            if store:
                store.log_change(
                    actor=actor,
                    source="monitor",
                    mode=mode,
                    advertiser_id=advertiser_id,
                    level="adgroup",
                    object_id=adgroup_id,
                    field="budget",
                    currency=currency,
                    old_value=current,
                    new_value=new_budget,
                    outcome="success",
                    guard_status="ok",
                    request_id=api.last_request_id or "",
                )
        if not sent:
            return "; ".join(notes) or "Không có nhóm quảng cáo có ngân sách."
    return ""


def _resolve_action(store: Storage, api_factory, action_id: int, approved: bool, actor: str = "") -> str:
    action = store.get_action(action_id)
    if not action or action["status"] != "pending":
        return ""
    if not approved:
        store.update_action(action_id, "rejected", "Người duyệt từ chối.")
        store.audit("ai_action", f"{action_id} rejected", actor, "")
        return ""
    if store.get_setting("monitor_emergency") == "1":
        store.update_action(action_id, "blocked", "Đang dừng khẩn cấp.")
        store.audit("ai_action", f"{action_id} blocked emergency", actor, "")
        return ""
    payload = action.get("payload") or json.loads(action.get("payload_json") or "{}")
    rule = {"action": payload.get("action") or "notify_only", "action_percent": payload.get("percent") or 0, "mode": "ask", "metric": "cpa", "threshold": 0}
    caps = monitor_mod.load_caps(store)
    decision = monitor_mod.evaluate_rule(
        rule,
        {"cpa": 1},
        caps,
        emergency=False,
        actions_10m=store.recent_action_count(600),
        changed_24h=store.budget_change_pct_24h(),
    )
    if rule["action"] in ("decrease_budget", "increase_budget", "pause_campaign") and decision["status"] == "blocked":
        store.update_action(action_id, "blocked", decision["reason"])
        store.audit("ai_action", f"{action_id} blocked {decision['reason']}", actor, "")
        return ""
    try:
        api = api_factory()
        note = _execute(api, action["advertiser_id"], rule, float(payload.get("percent") or 0), store=store, actor=actor or "web")
    except TikTokError as exc:
        store.update_action(action_id, "failed", redact(str(exc)))
        store.audit("ai_action", f"{action_id} failed {exc}", actor, "")
        return redact(str(exc))
    if note:
        store.update_action(action_id, "failed", note)
        store.audit("ai_action", f"{action_id} failed {note}", actor, "")
        return note
    store.update_action(action_id, "executed", "Đã duyệt và thực hiện.")
    store.audit("ai_action", f"{action_id} executed {rule['action']}", actor, "")
    return ""


_log = logging.getLogger("adflow")


def _redact_secrets(text: str, *secrets: str) -> str:
    """Mọi cảnh báo đồng bộ đi qua redact(), kèm token và app secret hiện tại."""
    return redact(text, *secrets)


class _OutputRedact(logging.Filter):
    adflow_output_redact = True

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            safe = redact(str(exc))
            try:
                exc.args = (safe,)
            except Exception:
                pass
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def _install_output_filter() -> None:
    for name in ("adflow", "werkzeug"):
        logger = logging.getLogger(name)
        if any(getattr(item, "adflow_output_redact", False) for item in logger.filters):
            continue
        logger.addFilter(_OutputRedact())


_install_output_filter()


def _safe_detail(exc: BaseException, *secrets: str) -> str:
    return _redact_secrets(str(exc), *secrets)[:300]


def _cross_mode(current: str, requested: str) -> bool:
    return {normalize_mode(current, ""), normalize_mode(requested, "")} == {"sandbox", "live"}


def _mode_label(mode: str) -> str:
    return {"mock": "MOCK", "sandbox": "Sandbox", "live": "Live"}.get(normalize_mode(mode, ""), mode)


def _stop_all(api_factory, store: Storage, source: str = "emergency_stop", actor: str = "admin") -> list[str]:
    import money_gateway

    store.set_setting("launch_halt", "1")
    store.set_setting("stop_all_active", "1")
    errors: list[str] = []
    try:
        with money_gateway.emergency_stop(store, "dừng khẩn cấp mọi tài khoản", actor=actor):
            for account in store.list_accounts():
                advertiser_id = account["advertiser_id"]
                try:
                    api = api_factory()
                    rows = _campaign_rows(api, advertiser_id)
                    if not rows:
                        continue
                    for note in _pause_campaigns(api, advertiser_id, rows, store, source=source, actor=actor):
                        errors.append(f"{advertiser_id}: {note}")
                except Exception as exc:
                    errors.append(f"{advertiser_id}: {_safe_detail(exc) or 'lỗi không xác định'}")
    finally:
        store.set_setting("stop_all_active", "")
    return errors


def _start_scheduler(app: Flask) -> None:
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True

    def account_loop() -> None:
        # Tài khoản online: license ngắn hạn, làm mới lúc mở app rồi mỗi giờ kiểm một lần (gọi mạng tối đa ~1 lần/ngày).
        time.sleep(5)
        while True:
            try:
                refresher = app.extensions["adflow"].get("account_refresh_once")
                if refresher:
                    with app.test_request_context():
                        refresher()
                checker = app.extensions["adflow"].get("check_update_once")
                if checker:
                    checker()
            except Exception:
                logging.getLogger("adflow").exception("account refresh")
            time.sleep(3600)

    threading.Thread(target=account_loop, name="adflow-account", daemon=True).start()

    def loop() -> None:
        while True:
            time.sleep(15 * 60)
            try:
                app.extensions["adflow"]["store"].purge_wizard_drafts(24)
                app.extensions["adflow"]["store"].recover_stuck_launches(90)
                app.extensions["adflow"]["store"].prune_changes()
                run_monitor_cycle(app)
            except Exception:
                pass

    threading.Thread(target=loop, name="adflow-monitor", daemon=True).start()


def apply_effective_mode(config, store=None):
    """Một chỗ chọn chế độ trước khi quyết định bật mock.

    ADFLOW_MODE trong môi trường hoặc .env (kể cả --mock) thắng preferred_mode đã lưu.
    Không có cả hai thì mặc định mock.
    """
    if getattr(config, "mode_from_env", False):
        return config
    if store is None:
        token_key = load_or_create_token_key(config.data_dir / "token.key", config.token_key_b64)
        store = Storage(config.db_path, token_key)
    saved = (store.get_setting("preferred_mode", "") or "").strip().lower()
    if release_build() and saved == "sandbox":
        apply_config_mode(config, "mock")
        store.set_setting("preferred_mode", "mock")
        store.set_setting("sandbox_retired_notice", "1")
        return config
    if saved in ("mock", "sandbox", "live"):
        apply_config_mode(config, saved)
    return config


def ensure_mock(config) -> None:
    global _mock_started
    if config.mode != "mock" or _mock_started:
        return
    from mock_tiktok import start_in_thread

    start_in_thread(config.mock_port)
    deadline = time.time() + 5
    import urllib.request

    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{config.mock_port}/healthz", timeout=0.5)
            _mock_started = True
            return
        except Exception:
            time.sleep(0.05)
    raise RuntimeError("Mock TikTok API không khởi động được.")


def reset_admin_password(config, *, ask_email=input) -> int:
    """Đặt lại mật khẩu quản trị trên máy này. Không mở server và không in mật khẩu."""
    import getpass

    from rcflow import password_problem

    token_key = load_or_create_token_key(config.data_dir / "token.key", config.token_key_b64)
    store = Storage(config.db_path, token_key)
    admins = [row for row in store.list_users() if row.get("role") == "admin"]
    if not admins:
        print("Không đặt lại được mật khẩu.")
        return 1
    if len(admins) == 1:
        email = str(admins[0]["email"] or "").strip().lower()
    else:
        email = str(ask_email("Email quản trị: ") or "").strip().lower()
        if email not in {str(row.get("email") or "").strip().lower() for row in admins}:
            print("Không đặt lại được mật khẩu.")
            return 1
    first = getpass.getpass("Mật khẩu mới: ")
    second = getpass.getpass("Nhập lại mật khẩu: ")
    problem = password_problem(first, second, email)
    if first == "Adflow@123":
        problem = problem or "Mật khẩu mặc định không dùng được ngoài chế độ mock."
    if problem:
        print("Không đặt lại được mật khẩu.")
        return 1
    store.upsert_user(email, hash_password(first), "admin")
    store.bump_session_epoch(email)
    store.audit("reset_admin_password", "đặt lại mật khẩu quản trị, thu hồi phiên", email, "console")
    store.set_setting("must_set_admin_password", "0")
    leftover = Path(config.data_dir) / "initial_admin_password"
    if leftover.exists():
        leftover.unlink()
    print("Đã đặt lại mật khẩu quản trị.")
    return 0


def prepare_server(argv: list[str] | None = None):
    """Đọc tham số, cấu hình và tạo app. Dùng chung cho bản console và bản desktop."""
    parser = argparse.ArgumentParser(description="AdFlow Pro")
    parser.add_argument("--mock", action="store_true", help="Chạy cùng máy chủ TikTok giả lập")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--reset-admin-password", action="store_true", help="Đặt lại mật khẩu quản trị ngay trên máy này, không mở server")
    args = parser.parse_args(argv)
    if args.reset_admin_password:
        try:
            config = load_config()
        except ConfigError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from None
        raise SystemExit(reset_admin_password(config))
    if args.mock:
        os.environ["ADFLOW_MODE"] = "mock"
    if args.port:
        os.environ["ADFLOW_PORT"] = str(args.port)
    if args.host:
        os.environ["ADFLOW_HOST"] = args.host
    try:
        config = load_config()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
    apply_effective_mode(config)
    class _RedactCallback(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            message = record.getMessage()
            if "/callback" in message and "auth_code=" in message:
                record.msg = message.split("?", 1)[0] + "?redacted"
                record.args = ()
            return True

    logging.getLogger("werkzeug").addFilter(_RedactCallback())
    if config.mode == "mock":
        ensure_mock(config)
    app = create_app(config, start_scheduler=True)
    if config.mode == "mock":
        seed_mock_connection(app)
    return app, config


def main(argv: list[str] | None = None) -> None:
    app, config = prepare_server(argv)
    if release_build():
        import threading
        import webbrowser

        url = f"http://localhost:{config.port}"

        def _open_browser() -> None:
            import urllib.request

            deadline = time.time() + 8
            while time.time() < deadline:
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{config.port}/healthz", timeout=0.4)
                    break
                except Exception:
                    time.sleep(0.1)
            print(url)
            print("Đóng cửa sổ console sẽ thoát AdFlow.")
            webbrowser.open(url)

        threading.Thread(target=_open_browser, daemon=True).start()
    app.run(host=config.host, port=config.port, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
