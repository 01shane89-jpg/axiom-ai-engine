"""The window allows the microphone for the engine's own page only."""

from axiom_ai_engine.app import same_origin

OWN = "http://127.0.0.1:40540/"


def test_own_page_is_allowed_on_any_path():
    assert same_origin("http://127.0.0.1:40540/", OWN)
    assert same_origin("http://127.0.0.1:40540/#chat=c0123456789ab", OWN)


def test_anything_else_is_not():
    for uri in ("http://127.0.0.1:40541/", "https://127.0.0.1:40540/", "http://example.com:40540/",
                "http://127.0.0.1.evil.com:40540/", "http://evil.com/?u=http://127.0.0.1:40540/", "", "not a url", "http://[::1"):
        assert not same_origin(uri, OWN), uri


def test_a_non_loopback_engine_url_never_auto_allows():
    assert not same_origin("http://192.168.1.5:40540/", "http://192.168.1.5:40540/")
