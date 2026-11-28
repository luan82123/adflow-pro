"""V3: tự cập nhật — so phiên bản, link Drive, tải + kiểm SHA-256, nút «Cập nhật ngay» chạy bộ cài /S /UPDATE."""
import hashlib
import io

import pytest

import updater

EXE = b"MZ" + b"\x90" * 5000
SHA = hashlib.sha256(EXE).hexdigest()


class _Resp(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(data):
    seen = []

    def fetch(req, timeout=0):
        seen.append(req.full_url)
        return _Resp(data)

    fetch.seen = seen
    return fetch


def test_version_rules():
    assert updater.is_newer("3.0.1+abc", "3.0.0+def")
    assert updater.is_newer("3.0.0+bbb", "3.0.0+aaa"), "cùng số khác bản build vẫn cập nhật"
    assert not updater.is_newer("2.0.0+fafda24", "3.0.0+aaa"), "không bao giờ về bản số nhỏ hơn"
    assert not updater.is_newer("3.0.0+aaa", "3.0.0+aaa")
    assert not updater.is_newer("3.1.0", "3.0.0+dev"), "bản dev không tự cập nhật"
    assert updater.is_newer("3.0.10", "3.0.9")


def test_drive_links_become_direct_downloads():
    d = updater.direct_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing")
    assert d == "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download&confirm=t"
    assert updater.direct_url("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp").endswith("id=1AbCdEfGhIjKlMnOp&export=download&confirm=t")
    assert updater.direct_url("https://cdn.example.com/a.exe") == "https://cdn.example.com/a.exe"
    assert updater.direct_url("http://cdn.example.com/a.exe") == ""


def test_download_verifies_sha_and_exe(tmp_path):
    good = updater.Updater(tmp_path)
    assert good.start("3.0.1+abc", "https://d.test/a.exe", SHA.upper(), opener=_opener(EXE))
    good.wait()
    assert good.snapshot()["status"] == "ready" and good.ready_path().read_bytes() == EXE
    # Mở lại app: file đã đúng thì không tải lại.
    again = updater.Updater(tmp_path)
    fetch = _opener(EXE)
    again.start("3.0.1+abc", "https://d.test/a.exe", SHA, opener=fetch)
    again.wait()
    assert again.snapshot()["status"] == "ready" and fetch.seen == []

    bad = updater.Updater(tmp_path / "b")
    bad.start("3.0.2", "https://d.test/a.exe", "0" * 64, opener=_opener(EXE))
    bad.wait()
    assert bad.snapshot()["status"] == "error" and "SHA-256" in bad.snapshot()["error"] and bad.ready_path() is None

    html = updater.Updater(tmp_path / "c")
    page = b"<html>Google Drive - Virus scan warning</html>"
    html.start("3.0.2", "https://d.test/a.exe", hashlib.sha256(page).hexdigest(), opener=_opener(page))
    html.wait()
    assert html.snapshot()["status"] == "error" and ".exe" in html.snapshot()["error"]
    assert not list((tmp_path / "c").glob("*.exe")) and not list((tmp_path / "c").glob("*.part"))
    assert not updater.Updater(tmp_path).start("3.0.3", "https://d.test/a.exe", "abc"), "thiếu SHA-256 thì không tự tải"


def test_banner_and_install_button(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_SELF_UPDATE", "1")
    import version

    monkeypatch.setattr(version, "APP_VERSION", "3.0.0+aaaaaaa")
    store = app.extensions["adflow"]["store"]
    store.set_setting("update_version", "3.0.1+bbbbbbb")
    store.set_setting("update_url", "https://d.test/a.exe")
    store.set_setting("update_sha256", SHA)
    worker = app.extensions["adflow"]["updater"]
    worker.start("3.0.1+bbbbbbb", "https://d.test/a.exe", SHA, opener=_opener(EXE))
    worker.wait()
    page = client.get("/help").get_data(as_text=True)
    assert "Cập nhật ngay" in page and "3.0.1+bbbbbbb" in page
    ran, exited = [], []
    app.extensions["adflow"]["update_runner"] = ran.append
    app.extensions["adflow"]["update_exit"] = lambda: exited.append(True)
    client.get("/settings")
    with client.session_transaction() as sess:
        token = sess["csrf"]
    resp = client.post("/update/install", data={"csrf": token})
    assert resp.status_code == 200 and "Đang cập nhật AdFlow" in resp.get_data(as_text=True)
    assert ran and ran[0][1:] == ["/S", "/UPDATE"] and ran[0][0].endswith("CaiDat.exe")
    import time

    time.sleep(1.8)
    assert exited == [True]
    status = client.get("/api/update/status").get_json()
    assert status["status"] == "installing"


def test_no_self_update_without_sha_shows_manual_link(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_SELF_UPDATE", "1")
    import version

    monkeypatch.setattr(version, "APP_VERSION", "3.0.0+aaaaaaa")
    store = app.extensions["adflow"]["store"]
    store.set_setting("update_version", "3.0.1")
    store.set_setting("update_url", "https://d.test/a.exe")
    store.set_setting("update_sha256", "")
    page = client.get("/help").get_data(as_text=True)
    assert "Tải bản mới" in page and "Cập nhật ngay" not in page
    store.set_setting("update_version", "2.0.0+fafda24")
    assert "update-banner" not in client.get("/help").get_data(as_text=True)
