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


def test_identity_problem_rules():
    import builder

    ok = {"identity_type": "TT_USER", "identity_id": "a", "display_name": "Chill", "can_push_video": True, "available_status": "AVAILABLE"}
    assert builder.identity_problem(ok) == ""
    assert "can_push_video" in builder.identity_problem({**ok, "can_push_video": False})
    assert "riêng tư" in builder.identity_problem({**ok, "available_status": "IS_PRIVATE_ACCOUNT"})
    assert builder.identity_problem({"identity_type": "AUTH_CODE", "can_push_video": False}) == ""
    assert builder.identity_problem({"identity_type": "TT_USER", "identity_id": "x"}) == "", "chưa rõ thì không chặn"


def test_unusable_channel_falls_back_or_blocks_before_campaign():
    import builder

    spec = builder.empty_spec()
    spec["ad"]["ad_format"] = "SINGLE_VIDEO"
    spec["ad"]["identity_type"] = "TT_USER"
    acc = {"advertiser_id": "1"}
    bad = {"advertiser_id": "1", "identity_type": "TT_USER", "identity_id": "chill", "display_name": "Chill Mỗi Ngày",
           "can_push_video": True, "available_status": "SCOPE_UNAVAILABLE"}
    good = {"advertiser_id": "1", "identity_type": "BC_AUTH_TT", "identity_id": "bc1", "identity_authorized_bc_id": "B", "can_push_video": True}
    picked = builder.resolve_identity(spec, acc, [bad, good], posted="TT_USER|chill|")
    assert picked["identity_id"] == "bc1", "kênh đã chọn mất quyền → dùng kênh khác của TK"
    blocked = builder.resolve_identity(spec, acc, [bad], posted="TT_USER|chill|")
    assert isinstance(blocked, str) and "Chill Mỗi Ngày" in blocked and "chưa cấp đủ quyền" in blocked
    assert isinstance(builder.resolve_identity(spec, acc, [bad]), str)
    # Kênh tốt như cũ: không đổi gì.
    fine = {**bad, "available_status": "AVAILABLE"}
    assert builder.resolve_identity(spec, acc, [fine], posted="TT_USER|chill|")["identity_id"] == "chill"


def test_final_submission_error_explains_channel(monkeypatch):
    runner = _runner(monkeypatch)

    class WithIdent(_Api):
        def identity_get(self, adv, *a, **k):
            return {"identity_list": [{"identity_id": "chill", "identity_type": "TT_USER", "display_name": "Chill", "can_push_video": False}]}

    api = WithIdent(fails=9)
    body = {"advertiser_id": "1", "creatives": [{"identity_id": "chill", "identity_type": "TT_USER"}], "ad_name": "x"}
    try:
        runner._invoke_create(api, "ad", body, {}, "ad_create")
        raise AssertionError("phải báo lỗi")
    except TikTokError as exc:
        assert "Submission failed" in str(exc) and "Chill" in str(exc) and "can_push_video" in str(exc)


class _Picky(_Api):
    """TikTok giả: từ chối mọi lần gửi còn nhạc tải lên M_UP; chấp nhận khi đổi nhạc."""

    def __init__(self, bad_music="M_UP", bad_ident=None):
        super().__init__(0)
        self.bad_music, self.bad_ident, self.sent = bad_music, bad_ident, []

    def ad_create(self, body):
        self.calls += 1
        self.sent.append(body)
        c = body["creatives"][0]
        if c.get("music_id") == self.bad_music or (self.bad_ident and c.get("identity_id") == self.bad_ident):
            raise TikTokError("Error: Submission failed. Try again.", code=40002, request_id="rx")
        return {"ad_ids": ["777"]}

    def image_info(self, adv, ids):
        return {"list": [{"image_url": "https://img/" + i} for i in ids]}

    def music_list(self, adv, search_type, **k):
        return {"musics": [{"music_id": "M_TT"}]}

    def identity_get(self, adv, *a, **k):
        return {"identity_list": [
            {"identity_id": "chill", "identity_type": "TT_USER", "display_name": "Chill", "can_push_video": True},
            {"identity_id": "bc1", "identity_type": "BC_AUTH_TT", "display_name": "Kênh BC", "identity_authorized_bc_id": "B", "can_push_video": True},
        ]}


def _carousel_body(**extra):
    creative = {"ad_format": "CAROUSEL_ADS", "image_ids": ["i1", "i2"], "music_id": "M_UP", "identity_id": "chill", "identity_type": "TT_USER"}
    creative.update(extra)
    return {"advertiser_id": "1", "adgroup_id": "2", "creatives": [creative]}


def test_rejected_uploaded_music_falls_back_to_tiktok_music(monkeypatch):
    runner = _runner(monkeypatch)
    api = _Picky()
    created = {"adgroup_id": "2"}
    out = runner._invoke_create(api, "ad", _carousel_body(), created, "ad_create")
    assert out == {"ad_ids": ["777"]} and api.sent[-1]["creatives"][0]["music_id"] == "M_TT"
    assert "nhạc TikTok gợi ý" in created["_notes"][0]


def test_rejected_channel_falls_back_to_other_channel(monkeypatch):
    runner = _runner(monkeypatch)
    api = _Picky(bad_music="none", bad_ident="chill")
    created = {"adgroup_id": "2"}
    out = runner._invoke_create(api, "ad", _carousel_body(), created, "ad_create")
    last = api.sent[-1]["creatives"][0]
    assert out == {"ad_ids": ["777"]} and last["identity_id"] == "bc1" and last["identity_type"] == "BC_AUTH_TT"
    assert last["identity_authorized_bc_id"] == "B" and "Kênh BC" in created["_notes"][0]


def test_display_name_with_tiktok_channel_is_dropped_first(monkeypatch):
    runner = _runner(monkeypatch)

    class NoName(_Picky):
        def ad_create(self, body):
            self.calls += 1
            self.sent.append(body)
            if body["creatives"][0].get("display_name"):
                raise TikTokError("Error: Submission failed. Try again.", code=40002)
            return {"ad_ids": ["888"]}

    api = NoName()
    created = {"adgroup_id": "2"}
    out = runner._invoke_create(api, "ad", _carousel_body(display_name="Shop ABC"), created, "ad_create")
    assert out == {"ad_ids": ["888"]} and api.sent[-1]["creatives"][0]["music_id"] == "M_UP", "chỉ bỏ tên, giữ nhạc"
    assert "tên hiển thị" in created["_notes"][0]


def test_everything_rejected_still_reports_error(monkeypatch):
    runner = _runner(monkeypatch)

    class Never(_Picky):
        def ad_create(self, body):
            self.calls += 1
            raise TikTokError("Error: Submission failed. Try again.", code=40002)

    api = Never()
    try:
        runner._invoke_create(api, "ad", _carousel_body(), {"adgroup_id": "2"}, "ad_create")
        raise AssertionError("phải báo lỗi")
    except TikTokError as exc:
        assert "Submission failed" in str(exc)
    assert api.calls == 3 + 3, "3 lần gốc + nhạc, kênh, cả hai"
