"""One test per bug that was found once, so that it stays away."""

import pytest
from support import FakeKopexa, answer, client

import kopexa


def test_an_unusable_200_to_a_write_names_its_status():
    with pytest.raises(kopexa.UncertainError) as caught:
        client(FakeKopexa(answer(b"<html>"))).assets.create("1", {"displayName": "x"})
    assert caught.value.status == 200


def test_a_malformed_proxy_in_the_environment_raises_our_error(monkeypatch):
    # requests raises a bare TypeError for a proxy without a host.
    monkeypatch.setenv("https_proxy", "http://user:pass@")
    with pytest.raises(kopexa.ConnectionError):
        kopexa.Kopexa(token="kpx_a", api_url="https://a.test", max_wait=0).spaces.list_page()
