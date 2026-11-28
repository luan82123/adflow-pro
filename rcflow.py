"""Onboarding, hướng dẫn và các helper của bản RC. Không ghi token hay mật khẩu."""

from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from flask import abort, jsonify, redirect, request, session, url_for

from broker_client import split_sealed
from version import APP_VERSION

_GUIDE_NAME = "HUONG-DAN-SU-DUNG.md"
_STEPS = ("welcome", "admin", "license", "connect", "done")


def password_problem(password: str, confirm: str, email: str) -> str:
    """≥ 10 ký tự, có chữ và số, khác email, hai ô khớp."""
    if password != confirm:
        return "Hai ô mật khẩu không khớp."
    if len(password) < 10:
        return "Mật khẩu cần ít nhất 10 ký tự."
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        return "Mật khẩu cần có cả chữ và số."
    if password.casefold() == (email or "").strip().casefold():
        return "Mật khẩu không được trùng email."
    return ""


def vn_expiry(exp: int) -> tuple[str | None, int | None]:
    """exp == 0 → (None, None). Ngược lại ngày dd/mm/yyyy theo giờ Việt Nam (UTC+7)."""
    if not exp:
        return None, None
    from datetime import datetime, timedelta, timezone

    moment = datetime.fromtimestamp(int(exp), timezone.utc) + timedelta(hours=7)
    today = datetime.now(timezone.utc) + timedelta(hours=7)
    return moment.strftime("%d/%m/%Y"), (moment.date() - today.date()).days


def license_status(lic) -> str:
    if lic is not None and getattr(lic, "valid", False):
        return "active"
    reason = (getattr(lic, "reason", "") or "").lower()
    if "hết hạn" in reason:
        return "expired"
    if "thu hồi" in reason:
        return "revoked"
    if not reason or "chưa có" in reason:
        return "none"
    return "invalid"


def lic_info(lic, store) -> dict:
    expires_at, days_left = vn_expiry(int(getattr(lic, "exp", 0) or 0))
    raw = store.read_license_token() if store is not None else ""
    masked = (raw[:12] + "…" + raw[-4:]) if raw else ""
    return {
        "status": license_status(lic),
        "plan": getattr(lic, "tier", "") or "",
        "expires_at": expires_at,
        "days_left": days_left,
        "key_masked": masked,
        "customer": getattr(lic, "customer", "") or "",
        "has_oauth": bool(lic is not None and lic.allows("oauth")),
        "installation_id": store.installation_id() if store is not None else "",
    }


def onboarding_state(store) -> dict:
    raw = store.get_setting("onboarding_state", "") or ""
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return {
        "done": [step for step in parsed.get("done") or [] if step in _STEPS],
        "skipped": [step for step in parsed.get("skipped") or [] if step in _STEPS],
        "completed_at": str(parsed.get("completed_at") or ""),
    }


def save_onboarding_state(store, state: dict) -> None:
    store.set_setting(
        "onboarding_state",
        json.dumps(
            {
                "done": state.get("done") or [],
                "skipped": state.get("skipped") or [],
                "completed_at": state.get("completed_at") or "",
            },
            ensure_ascii=False,
        ),
    )


def onboarding_pending(store) -> int | None:
    """Số bước còn lại. None khi đã xong hoặc đây là bản cài cũ."""
    if store.get_setting("must_set_admin_password") == "1":
        return 4
    state = onboarding_state(store)
    if state.get("completed_at") or store.get_setting("onboarding_completed_at"):
        return None
    if store.read_license_token() or store.read_token() or store.get_setting("preferred_mode"):
        return None
    if store.user_count() and store.get_setting("must_set_admin_password") != "1":
        return None
    remaining = [step for step in ("admin", "license", "connect", "done") if step not in state["done"] and step not in state["skipped"]]
    return len(remaining) or None


def is_broker_paste(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    if "adflowb1." in raw or split_sealed(raw):
        return True
    lowered = raw.lower()
    return "r=" in lowered and "sig=" in lowered


def auth_code_from_text(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    query_text = raw
    if "://" in raw or raw.startswith("/") or raw.startswith("?"):
        query_text = urlsplit(raw if "://" in raw else "http://localhost" + (raw if raw.startswith("/") else "/" + raw)).query
    elif "auth_code=" not in raw and "code=" not in raw:
        return ""
    else:
        query_text = raw.split("?", 1)[-1]
    found = parse_qs(query_text, keep_blank_values=False)
    values = found.get("auth_code") or found.get("code") or []
    return str(values[0]) if values else ""


def plainnum(value) -> str:
    """Số cho ô nhập. Không dùng dạng khoa học."""
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number != number or number in (float("inf"), float("-inf")):
        return ""
    if number == int(number):
        return str(int(number))
    return format(number, "f").rstrip("0").rstrip(".")


def _inline(text: str) -> str:
    escaped = html.escape(text)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return escaped


def guide_html(markdown: str) -> str:
    """HTML tự chứa, không CDN. Chỉ các thẻ do renderer sinh, sau khi escape."""
    out: list[str] = []
    in_code = False
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for line in markdown.splitlines():
        if line.startswith("```"):
            close_list()
            if in_code:
                out.append("</code></pre>")
                in_code = False
            else:
                out.append('<pre class="af-help-pre"><code>')
                in_code = True
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        if line.startswith("#"):
            close_list()
            level = min(max(len(line) - len(line.lstrip("#")), 1), 4)
            out.append(f"<h{level}>{html.escape(line[level:].strip())}</h{level}>")
            continue
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(line[2:].strip())}</li>")
            continue
        close_list()
        if line.strip():
            out.append(f"<p>{_inline(line.strip())}</p>")
    close_list()
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


def load_guide(root: Path) -> str:
    path = Path(root) / "docs" / _GUIDE_NAME
    if not path.is_file():
        return ""
    return guide_html(path.read_text(encoding="utf-8"))


def loopback() -> bool:
    host = request.remote_addr or ""
    return host in {"127.0.0.1", "::1", "localhost"}


def attach(app, *, store, config, render, license_state, oauth_is_broker) -> None:
    """Route onboarding, trợ giúp và giới thiệu. broker_finish nằm trong app.py."""

    def _step(raw: str) -> str:
        return raw if raw in _STEPS else "welcome"

    def _admin_view() -> dict:
        email = ""
        users = store.list_users()
        if users:
            email = users[0].get("email") or ""
        return {
            "done": store.get_setting("must_set_admin_password") != "1",
            "email": email,
            "error": session.pop("onboarding_admin_error", "") or "",
        }

    def _connect_view() -> dict:
        if store.broker_session_pending():
            return {"state": "pending", "retry_after": 300, "accounts": [], "account_count": 0}
        raw = store.get_setting("connect_result", "") or ""
        try:
            saved = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            saved = {}
        meta = store.token_meta("sandbox" if config.mode == "sandbox" else "live")
        accounts = [
            {"advertiser_id": row.get("advertiser_id") or "", "name": row.get("name") or ""}
            for row in store.list_accounts()
        ]
        if saved.get("state") == "error" and not meta.get("connected"):
            return {
                "state": "error",
                "error_code": saved.get("error_code") or "unknown",
                "retry_after": int(saved.get("retry_after") or 300),
                "request_id": saved.get("request_id") or "",
                "accounts": [],
                "account_count": 0,
            }
        if meta.get("connected"):
            return {"state": "success", "accounts": accounts, "account_count": len(accounts), "retry_after": 300}
        return {"state": "idle", "retry_after": 300, "accounts": [], "account_count": 0}

    def _page(step: str, **extra):
        state = onboarding_state(store)
        mode = "broker" if oauth_is_broker() else "byo"
        body = {
            "step": step,
            "onb": {"done": state["done"], "skipped": state["skipped"]},
            "admin_setup": _admin_view(),
            "lic_info": lic_info(license_state(), store),
            "license_error": session.pop("license_error", "") or "",
            "connect": _connect_view(),
            "oauth_mode": mode,
            "byo": {
                "app_id": config.app_id or store.get_setting("app_id") or "",
                "has_secret": bool(config.app_secret or store.get_secret_setting("app_secret")),
            },
            "app_version": APP_VERSION,
        }
        body.update(extra)
        return render("onboarding.html", **body)

    @app.get("/welcome")
    def onboarding():
        step = _step(request.args.get("step") or "welcome")
        # V2: tài khoản email đã thay bước «quản trị» và «license».
        if app.extensions.get("adflow_flags", {}).get("email_login") and step in ("welcome", "admin", "license"):
            step = "connect"
        if store.get_setting("must_set_admin_password") == "1" and step != "admin":
            return redirect(url_for("onboarding", step="admin"))
        if step == "done" and store.get_setting("must_set_admin_password") != "1":
            state = onboarding_state(store)
            state["completed_at"] = state.get("completed_at") or time.strftime("%Y-%m-%d %H:%M:%S")
            if "done" not in state["done"]:
                state["done"] = list(state["done"]) + ["done"]
            save_onboarding_state(store, state)
            store.set_setting("onboarding_completed_at", state["completed_at"])
        return _page(step)

    @app.post("/welcome/skip")
    def onboarding_skip():
        if store.get_setting("must_set_admin_password") == "1":
            session["onboarding_admin_error"] = "Đặt mật khẩu quản trị trước khi bỏ qua."
            return redirect(url_for("onboarding", step="admin"))
        state = onboarding_state(store)
        if request.form.get("skip_all") == "1":
            state["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_onboarding_state(store, state)
            store.set_setting("onboarding_completed_at", state["completed_at"])
            return redirect(url_for("index"))
        step = _step(request.form.get("step") or "welcome")
        if step not in state["skipped"]:
            state["skipped"] = list(state["skipped"]) + [step]
        save_onboarding_state(store, state)
        order = list(_STEPS)
        nxt = order[min(order.index(step) + 1, len(order) - 1)]
        if nxt == "done":
            return redirect(url_for("onboarding", step="done"))
        return redirect(url_for("onboarding", step=nxt))

    @app.post("/welcome/admin")
    def onboarding_admin():
        if store.get_setting("must_set_admin_password") != "1":
            return redirect(url_for("onboarding", step="license"))
        if not loopback():
            abort(403)
        email = (request.form.get("admin_email") or "").strip().lower()
        problem = password_problem(
            request.form.get("new_password") or "",
            request.form.get("new_password_confirm") or "",
            email,
        )
        if config.mode != "mock" and (request.form.get("new_password") or "") == "Adflow@123":
            problem = problem or "Mật khẩu mặc định không dùng được ngoài chế độ mock."
        if "@" not in email:
            problem = problem or "Email quản trị không hợp lệ."
        if problem:
            session["onboarding_admin_error"] = problem
            return redirect(url_for("onboarding", step="admin"))
        from security import hash_password

        users = store.list_users()
        if users and users[0].get("email") and users[0]["email"] != email:
            store._write("UPDATE users SET email = ? WHERE email = ?", (email, users[0]["email"]))
        store.upsert_user(email, hash_password(request.form.get("new_password") or ""), "admin")
        epoch = store.bump_session_epoch(email)
        user = store.get_user(email)
        session["user_id"] = user["id"]
        session["auth_epoch"] = epoch
        session["logged_in"] = True
        store.set_setting("must_set_admin_password", "0")
        note = store.db_path.parent / "initial_admin_password"
        if note.exists():
            try:
                note.write_bytes(b"\0" * max(note.stat().st_size, 1))
            except OSError:
                pass
            note.unlink(missing_ok=True)
        state = onboarding_state(store)
        if "admin" not in state["done"]:
            state["done"] = list(state["done"]) + ["admin"]
        save_onboarding_state(store, state)
        return redirect(url_for("onboarding", step="license"))

    @app.get("/onboarding/status")
    def onboarding_status():
        view = _connect_view()
        payload = {
            "state": view.get("state") or "idle",
            "error_code": view.get("error_code") or "",
            "retry_after": int(view.get("retry_after") or 300),
            "account_count": int(view.get("account_count") or 0),
        }
        response = jsonify(payload)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/onboarding/connect/cancel")
    def onboarding_connect_cancel():
        store.clear_pending_broker_sessions()
        store.set_setting("connect_result", json.dumps({"state": "idle"}))
        return redirect(url_for("onboarding", step="connect"))

    @app.get("/help")
    @app.get("/help/<topic>")
    def help_page(topic: str = "bat-dau"):
        return render(
            "help.html",
            topic=topic,
            app_version=APP_VERSION,
            guide_html=load_guide(config.root),
        )

    @app.get("/about")
    def about_page():
        from appconfig import SUPPORT_CONTACT

        return render(
            "about.html",
            app_version=APP_VERSION,
            build_info=APP_VERSION.split("+", 1)[-1] if "+" in APP_VERSION else APP_VERSION,
            lic_info=lic_info(license_state(), store),
            installation_id=store.installation_id(),
            oauth_mode="broker" if oauth_is_broker() else "byo",
            support_contact=SUPPORT_CONTACT,
            data_dir=str(config.data_dir),
        )
