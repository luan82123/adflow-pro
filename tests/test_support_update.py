"""Gửi báo lỗi từ app + dải «Có bản mới»."""
import re


def _login_csrf(client):
    page = client.get("/help")
    m = re.search(r'name="csrf" value="([^"]+)"', page.get_data(as_text=True))
    return page, (m.group(1) if m else "")


def test_support_report_sends_redacted_log(client, app, monkeypatch):
    import broker_client

    sent = {}

    def fake_send(base, body, timeout=0):
        sent.update(body)
        return 42

    monkeypatch.setattr(broker_client, "send_report", fake_send)
    import os
    from pathlib import Path

    data_dir = Path(os.environ["ADFLOW_DATA"])
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    (data_dir / "logs" / "adflow.log").write_text("dòng lỗi pixel\n", encoding="utf-8")
    page, token = _login_csrf(client)
    assert "Gửi báo lỗi" in page.get_data(as_text=True)
    res = client.post("/support/report", data={"csrf": token, "note": "pixel lỗi"}, follow_redirects=True)
    assert "Đã gửi báo lỗi #42" in res.get_data(as_text=True)
    assert sent["note"] == "pixel lỗi"
    assert len(sent["installation_id"]) == 32
    assert "dòng lỗi pixel" in sent["log"]


def test_update_banner_only_when_version_differs(client, app):
    store = app.extensions["adflow"]["store"]
    import version

    store.set_setting("update_version", version.APP_VERSION)
    assert "update-banner" not in client.get("/help").get_data(as_text=True)
    store.set_setting("update_version", "9.9.9")
    store.set_setting("update_url", "https://drive.example.com/x.zip")
    store.set_setting("update_notes", "Sửa lỗi ảnh")
    html = client.get("/help").get_data(as_text=True)
    if version.APP_VERSION.endswith("+dev"):
        assert "update-banner" not in html
    else:
        assert "update-banner" in html and "drive.example.com" in html


def test_banner_shows_on_release_version(client, app, monkeypatch):
    import version

    monkeypatch.setattr(version, "APP_VERSION", "1.0.0-rc+aaaaaaa")
    store = app.extensions["adflow"]["store"]
    store.set_setting("update_version", "1.0.0-rc+bbbbbbb")
    store.set_setting("update_url", "https://drive.example.com/x.zip")
    html = client.get("/help").get_data(as_text=True)
    assert "update-banner" in html and "1.0.0-rc+bbbbbbb" in html and "Tải bản mới" in html


def test_v2_never_offers_v1_as_update(client, app, monkeypatch):
    import version

    monkeypatch.setattr(version, "APP_VERSION", "2.0.0+aaaaaaa")
    store = app.extensions["adflow"]["store"]
    store.set_setting("update_version", "1.0.0-rc+625063f")
    store.set_setting("update_url", "https://drive.example.com/v1.zip")
    assert "update-banner" not in client.get("/help").get_data(as_text=True)
    store.set_setting("update_version", "2.0.0+bbbbbbb")
    assert "update-banner" in client.get("/help").get_data(as_text=True)
