"""The whole way over a setup page."""

import json
from urllib.parse import parse_qsl, urlsplit

import pytest
from support import API, KEY, FakeClock, FakeKopexa, answer

import kopexa
from kopexa import AppSetup

YES = answer({"installation_id": "in-1"})


class Browser:
    """A person's browser with its session, and the Kopexa it talks to."""

    def __init__(self, monkeypatch, *answers):
        self.session = {}
        self.clock = FakeClock()
        self.kopexa = FakeKopexa(*answers)
        monkeypatch.setattr("kopexa.client.HTTP", lambda **_: self.kopexa)

    def setup(self, app_id="42"):
        # What a session does between two requests.
        self.session = json.loads(json.dumps(self.session))
        return AppSetup(
            app_id=app_id, private_key=KEY, session=self.session, api_url=API, clock=self.clock
        )

    def back(self, link, **changes):
        query = dict(parse_qsl(urlsplit(link).query))
        query = {"installation_id": "in-1", "setup_code": "ksc_1", **query, **changes}
        return self.setup().finish({k: v for k, v in query.items() if v is not None})


@pytest.fixture
def browser(monkeypatch):
    return Browser(monkeypatch, YES)


def test_the_whole_way(browser):
    link = browser.setup().start()
    assert link.startswith("https://app.kopexa.com/apps/42/install?state=")
    assert browser.setup().installation_id is None
    assert browser.back(link) is None
    assert browser.setup().installation_id == "in-1"
    [call] = browser.kopexa.calls
    assert call.body == {
        "setup_code": "ksc_1",
        "state": dict(parse_qsl(urlsplit(link).query))["state"],
    }
    assert browser.kopexa.token_calls[0].body["installation_id"] == "in-1"
    assert browser.kopexa.closed
    browser.setup().end()
    assert browser.setup().installation_id is None
    assert browser.session == {}


def test_every_start_has_its_own_state(browser):
    first, second = browser.setup().start(), browser.setup().start("in-1")
    assert "installation_id=in-1" in second
    with pytest.raises(kopexa.InvalidInputError):
        browser.back(first)
    assert browser.kopexa.token_calls == []


def test_without_a_proof_once_to_kopexa(browser):
    for prepare in (lambda: None, lambda: browser.setup().start()):
        browser.session = {}
        prepare()
        link = browser.setup().finish("installation_id=in-1&setup_action=update")
        assert "installation_id=in-1" in link
        with pytest.raises(kopexa.SetupUnavailableError):
            browser.setup().finish("installation_id=in-1&setup_action=update")
    link = browser.setup().finish("installation_id=in-1")
    assert browser.back(link) is None


def test_no_code_is_no_loop(browser):
    with pytest.raises(kopexa.SetupUnavailableError):
        browser.back(browser.setup().start(), setup_code=None)


def test_good_for_one_return(browser):
    link = browser.setup().start()
    assert browser.back(link) is None
    with pytest.raises(kopexa.InvalidInputError):
        browser.back(link)
    assert browser.setup().installation_id is None, "a doubtful return ends the setup"


def test_another_browser(browser):
    link = browser.setup().start()
    browser.session = {}
    with pytest.raises(kopexa.InvalidInputError):
        browser.back(link)


def test_a_refusal_confirms_nobody(monkeypatch):
    browser = Browser(monkeypatch, answer({"error": "invalid_grant"}, 400))
    with pytest.raises(kopexa.SetupRefusedError):
        browser.back(browser.setup().start())
    assert browser.setup().installation_id is None
    assert browser.session == {}


def test_both_end_by_themselves(browser):
    link = browser.setup().start()
    browser.clock.now += 3600
    with pytest.raises(kopexa.InvalidInputError):
        browser.back(link)
    assert browser.back(browser.setup().start()) is None
    browser.clock.now += 1799
    assert browser.setup().installation_id == "in-1"
    browser.clock.now += 1
    assert browser.setup().installation_id is None


def test_another_app(browser):
    link = browser.setup("43").start()
    with pytest.raises(kopexa.InvalidInputError):
        browser.back(link)
    assert browser.back(browser.setup().start()) is None
    assert browser.setup("43").installation_id is None


@pytest.mark.parametrize("junk", ["x", 5, None, {}, {"app_id": "42", "until": "x"}])
def test_junk_in_the_session(browser, junk):
    browser.session = {"kopexa_setup_started": junk, "kopexa_setup_confirmed": junk}
    assert browser.setup().installation_id is None
    with pytest.raises(kopexa.InvalidInputError):
        browser.setup().finish(f"installation_id=i&setup_code=c&state={'s' * 43}")


def test_wrong_app_ids(browser):
    with pytest.raises(kopexa.InvalidInputError):
        browser.setup("4/2").start()
    assert browser.session == {}
