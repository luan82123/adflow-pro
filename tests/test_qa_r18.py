"""QA R18: video trên form thật, huỷ không treo job, và trạng thái ENABLE."""

import io
import time
from html.parser import HTMLParser

import builder
from tiktok_api import TikTokAPI

A = "7200000000000002001"
def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


MP4 = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 32)


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _spec(name: str) -> dict:
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = name
    spec["campaign"]["operation_status"] = "ENABLE"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


class _Form(HTMLParser):
    """Đọc đúng các control một trình duyệt gửi, không thêm field ẩn."""

    def __init__(self):
        super().__init__()
        self.forms = []
        self._form = None
        self._select = None
        self._option = None
        self._textarea = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "form":
            self._form = {"id": data.get("id") or "", "fields": [], "files": [], "buttons": [], "selects": {}}
            self.forms.append(self._form)
            return
        if self._form is None or data.get("disabled") is not None:
            return
        if tag == "input":
            name = data.get("name")
            if not name:
                return
            kind = (data.get("type") or "text").lower()
            if kind == "file":
                self._form["files"].append(name)
            elif kind in ("submit", "button", "image"):
                self._form["buttons"].append((name, data.get("value") or ""))
            elif kind in ("checkbox", "radio"):
                if "checked" in data:
                    self._form["fields"].append((name, data.get("value") or "on"))
            else:
                self._form["fields"].append((name, data.get("value") or ""))
        elif tag == "select" and data.get("name"):
            self._select = {"name": data["name"], "options": [], "selected": None}
        elif tag == "option" and self._select is not None:
            self._option = {"value": data.get("value", ""), "selected": "selected" in data}
        elif tag == "textarea" and data.get("name"):
            self._textarea = {"name": data["name"], "text": ""}

    def handle_data(self, data):
        if self._textarea is not None:
            self._textarea["text"] += data

    def handle_endtag(self, tag):
        if tag == "option" and self._option is not None and self._select is not None:
            self._select["options"].append(self._option)
            if self._option["selected"] and self._select["selected"] is None:
                self._select["selected"] = self._option["value"]
            self._option = None
        elif tag == "select" and self._select is not None and self._form is not None:
            value = self._select["selected"]
            if value is None and self._select["options"]:
                value = self._select["options"][0]["value"]
            self._form["selects"][self._select["name"]] = self._select["options"]
            self._form["fields"].append((self._select["name"], value or ""))
            self._select = None
        elif tag == "textarea" and self._textarea is not None and self._form is not None:
            self._form["fields"].append((self._textarea["name"], self._textarea["text"]))
            self._textarea = None
        elif tag == "form":
            self._form = None


def _wizard_form(page: str):
    parser = _Form()
    parser.feed(page)
    form = next(item for item in parser.forms if item["id"] == "tpl-form")
    return form


def _post_wizard(client, page: str, *, filename: str | None, library: str | None = None, action: str = "save"):
    form = _wizard_form(page)
    fields = []
    for key, value in form["fields"]:
        if key == "name" and not value:
            value = "Mau Smart+"
        if key == "budget_VND" and not str(value or "").strip().lstrip("0"):
            value = "300000"
        if key == "pixel_id" and not value:
            value = next((opt["value"] for opt in form["selects"].get("pixel_id", []) if opt["value"]), "")
        if key == "library_video" and library is not None:
            value = library
        fields.append((key, value))
    if action:
        fields.append(("action", action))
    data = {key: [] for key, _value in fields}
    for key, value in fields:
        data[key].append(value)
    payload = {key: value[0] if len(value) == 1 else value for key, value in data.items()}
    if filename:
        payload["new_videos"] = (io.BytesIO(MP4), filename)
    return client.post("/wizard", data=payload, follow_redirects=False)


def test_rendered_wizard_upload_and_resave_keep_the_video(client, app):
    page = client.get("/wizard").get_data(as_text=True)
    form = _wizard_form(page)
    names = {key for key, _value in form["fields"]}
    assert "new_videos" in form["files"]
    assert "video_id" not in names
    assert "keep_videos" not in names
    saved = _post_wizard(client, page, filename="quang-cao.mp4")
    assert saved.status_code == 302, saved.get_data(as_text=True)
    assert "Thiếu video_id" not in saved.get_data(as_text=True)
    store = app.extensions["adflow"]["store"]
    template = store.list_templates()[0]
    video_id = template["spec"]["video_id"]
    assert video_id
    assert template["spec"]["videos"]

    edit = client.get(f"/templates/{template['id']}").get_data(as_text=True)
    again = _wizard_form(edit)
    kept = [value for key, value in again["fields"] if key == "keep_videos"]
    assert kept
    assert "video_id" not in {key for key, _value in again["fields"]}
    resent = _post_wizard(client, edit, filename=None)
    assert resent.status_code == 302, resent.get_data(as_text=True)
    fresh = store.get_template(template["id"])
    assert fresh["spec"]["video_id"] == video_id

    library_page = client.get("/wizard").get_data(as_text=True)
    picked = _wizard_form(library_page)
    choice = next(opt["value"] for opt in picked["selects"]["library_video"] if opt["value"])
    reused = _post_wizard(client, library_page, filename=None, library=choice)
    assert reused.status_code == 302, reused.get_data(as_text=True)
    second = store.list_templates()[0]
    assert second["spec"]["video_id"] == video_id


def test_cancel_does_not_requeue_and_ignores_finished_jobs(client, app):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    token = _csrf(client)
    name = "R18STUCK FAIL"
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    deadline = time.time() + 8
    while time.time() < deadline and store.get_job(dry_id)["status"] != "success":
        time.sleep(0.05)
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    deadline = time.time() + 8
    while time.time() < deadline and store.get_job(real_id)["status"] not in ("success", "failed", "partial"):
        time.sleep(0.05)
    store.set_setting(f"job_cancel:{real_id}", "1")
    store.update_job_status(real_id, "cancelled")
    store._write("UPDATE job_items SET status = 'pending', error = NULL WHERE job_id = ?", (real_id,))
    assert jobs.resume_stuck(real_id) is False
    assert store.get_job(real_id)["status"] == "cancelled"
    jobs.resume_incomplete()
    time.sleep(0.3)
    assert store.get_job(real_id)["status"] == "cancelled"
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert store.get_job(real_id)["status"] == "cancelled"
    assert "Lượt đã huỷ." in follow.get_data(as_text=True) or store.get_job(real_id)["status"] != "queued"

    done = store.create_job("R18DONE", _spec("R18DONE"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    store.update_job_status(done, "success")
    blocked = client.post(f"/jobs/{done}/cancel", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Chỉ huỷ được" in blocked.get_data(as_text=True)
    assert store.get_job(done)["status"] == "success"
    assert store.get_setting(f"job_cancel:{done}") != "1"

    stopped = store.create_job("R18STOP", _spec("R18STOP"), [{"advertiser_id": A, "overrides": {}}], dry_run=False)
    store.update_job_status(stopped, "stopped")
    page = client.get(f"/jobs/{stopped}").get_data(as_text=True)
    assert ">Huỷ</button>" in page


def test_inflight_create_is_disabled_when_stop_arrives(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    original = TikTokAPI.campaign_create

    def wrapped(self, body):
        store.set_setting("launch_halt", "1")
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", wrapped)
    spec = _spec("R18FLY")
    job_id = store.create_job("R18FLY", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False)
    app.extensions["adflow"]["jobs"]._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    result = app.extensions["adflow"]["jobs"].runner.call(
        store.get_job(job_id)["items"][0],
        spec,
        dry_run=False,
        owner_job_id=job_id,
        on_halt=lambda: store.get_setting("launch_halt") == "1",
    )
    assert result.get("halted") is True
    rows = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token()).campaign_get(A).get("list") or []
    mine = [row for row in rows if str(row.get("campaign_name") or "").startswith("R18FLY")]
    assert len(mine) == 1
    assert mine[0]["operation_status"] == "DISABLE"


def test_enable_status_turns_the_ad_on_too():
    enabled = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "TRAFFIC",
                "status": "ENABLE",
                "campaign_name": "Bat",
                "video_id": "v",
                "ad_texts": "Noi dung",
                "landing_url": "https://example.com",
            }
        )
    )
    body = builder.payloads(A, enabled)
    assert body["campaign"]["operation_status"] == "ENABLE"
    assert body["adgroup"]["operation_status"] == "ENABLE"
    assert body["ad"]["operation_status"] == "ENABLE"
    assert body["ad"]["creatives"][0]["operation_status"] == "ENABLE"
    disabled = builder.template_to_spec(builder.form_to_template({"objective": "TRAFFIC", "status": "DISABLE", "video_id": "v"}))
    off = builder.payloads(A, disabled)
    assert off["ad"]["operation_status"] == "DISABLE"


def test_objective_labels_cover_every_objective(client, app):
    labels = {key: builder.objective_label(key) for key in builder.OBJECTIVE_MATRIX}
    assert len(labels) == 10
    assert len(set(labels.values())) == 10
    assert labels["WEB_CONVERSIONS"] == "Chuyển đổi website"
    assert labels["TRAFFIC"] == "Lưu lượng truy cập"
    store = app.extensions["adflow"]["store"]
    for key, label in labels.items():
        store.save_template(label, {"objective": key, "videos": [], "budget_level": "adgroup", "budget_type": "daily", "budgets": {"VND": 1, "USD": 1, "GBP": 1}, "status": "DISABLE", "mode": "smart_plus"})
    page = client.get("/templates").get_data(as_text=True)
    for label in labels.values():
        assert label in page
    assert "else 'Lưu lượng truy cập'" not in page
