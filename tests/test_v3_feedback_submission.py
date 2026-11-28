"""Phản hồi 28/11 (V3): tạo quảng cáo bị TikTok trả «Error: Submission failed. Try again» → đối soát rồi thử lại."""
import bulk
from tiktok_api import TikTokError


class _Api:
    def __init__(self, fails):
        self.fails = fails
        self.calls = 0

    def ad_create(self, body):
        self.calls += 1
        if self.calls <= self.fails:
            raise TikTokError("Error: Submission failed. Try again", code=40002, request_id="r1")
        return {"ad_ids": ["999"]}

    def ad_get(self, advertiser_id, *a, **k):
        return {"list": []}


def _runner(monkeypatch):
    monkeypatch.setattr(bulk, "SUBMISSION_RETRY_WAITS", (0.0, 0.0))
    import money_gateway

    monkeypatch.setattr(money_gateway, "call", lambda api, name, body, intent=None: getattr(api, name)(body))
    runner = bulk.ItemRunner(lambda: None)
    runner._in_progress_wait = lambda: 0.0
    return runner


def test_submission_failed_is_retried(monkeypatch):
    runner = _runner(monkeypatch)
    api = _Api(fails=2)
    out = runner._invoke_create(api, "ad", {"advertiser_id": "1", "adgroup_id": "2", "ad_name": "x"}, {"adgroup_id": "2"}, "ad_create")
    assert out == {"ad_ids": ["999"]} and api.calls == 3


def test_submission_failed_gives_up_after_two_retries(monkeypatch):
    runner = _runner(monkeypatch)
    api = _Api(fails=5)
    try:
        runner._invoke_create(api, "ad", {"advertiser_id": "1", "adgroup_id": "2", "ad_name": "x"}, {"adgroup_id": "2"}, "ad_create")
        raise AssertionError("phải báo lỗi")
    except TikTokError as exc:
        assert "Submission failed" in str(exc)
    assert api.calls == 3


def test_other_errors_not_retried(monkeypatch):
    runner = _runner(monkeypatch)

    class Bad(_Api):
        def ad_create(self, body):
            self.calls += 1
            raise TikTokError("Invalid identity", code=40002)

    api = Bad(0)
    try:
        runner._invoke_create(api, "ad", {"advertiser_id": "1"}, {}, "ad_create")
    except TikTokError:
        pass
    assert api.calls == 1


def test_job_page_has_report_button(client, app):
    store = app.extensions["adflow"]["store"]
    jid = store.create_job("Lượt thử", {"campaign": {}}, [{"advertiser_id": "7200000000000002001", "spec": {}}], True)
    html = client.get(f"/jobs/{jid}").get_data(as_text=True)
    assert "Gửi báo lỗi cho người bán" in html and f"Lượt chạy #{jid} bị lỗi" in html


def test_create_failure_is_logged_with_request_id(monkeypatch, caplog):
    runner = _runner(monkeypatch)
    api = _Api(fails=5)
    with caplog.at_level("WARNING", logger="adflow.bulk"):
        try:
            runner._invoke_create(api, "ad", {"advertiser_id": "1", "identity_type": "TT_USER", "ad_name": "x"}, {}, "ad_create")
        except TikTokError:
            pass
    text = caplog.text
    assert "request_id=r1" in text and "TT_USER" in text and "code=40002" in text
