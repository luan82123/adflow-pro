"""R42: không hạ https xuống http, và example.test chỉ ở mode mock."""

import urllib.error
import urllib.request

from tiktok_api import _SameHostRedirect, poster_url_allowed


def test_https_to_http_on_the_same_explicit_port_is_not_followed():
    handler = _SameHostRedirect()
    request = urllib.request.Request(
        "https://sandbox-ads.tiktok.com:8443/open_api/v1.3/campaign/get/",
        headers={"Access-Token": "tok-r42"},
    )
    try:
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            None,
            "http://sandbox-ads.tiktok.com:8443/open_api/v1.3/campaign/get/",
        )
        raised = False
    except urllib.error.HTTPError as exc:
        raised = True
        assert exc.code == 302
        assert "tok-r42" not in str(exc)
    assert raised


def test_example_test_poster_is_only_allowed_in_mock_mode():
    assert poster_url_allowed("https://example.test/cover.jpg", mode="mock")
    assert poster_url_allowed("https://cdn.example.test/cover.jpg", mode="mock")
    assert not poster_url_allowed("https://example.test/cover.jpg", mode="sandbox")
    assert not poster_url_allowed("https://example.test/cover.jpg", mode="live")
    assert not poster_url_allowed("https://example.test/cover.jpg", mode="")
