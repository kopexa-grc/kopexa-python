"""Who is at the setup URL."""

import hashlib
import pickle
from urllib.parse import parse_qsl, urlsplit

import pytest
from support import API, BROKEN, NEVER_SENT, FakeClock, FakeKopexa, answer, client
from test_auth import _jwk, verify

import kopexa
from kopexa._http import NoAnswer
from kopexa.keys import b64url

STATE = "s" * 43
YES = answer({"installation_id": "inst_1"})


def refused(status, code, **headers):
    return answer({"error": code, "error_description": "no"}, status, **headers)


def confirm(*answers, clock=None, **options):
    fake = FakeKopexa(*answers)
    try:
        return fake, client(fake, clock, **options).confirm_setup("ksc_1", state=STATE)
    except kopexa.KopexaError as error:
        return fake, error


def test_the_link():
    state = kopexa.new_state()
    link = kopexa.install_link("42", state=state, installation_id="in-1")
    assert urlsplit(link)._replace(query="").geturl() == "https://app.kopexa.com/apps/42/install"
    assert dict(parse_qsl(urlsplit(link).query)) == {"state": state, "installation_id": "in-1"}
    odd = "a+b/c=" * 5
    assert dict(parse_qsl(urlsplit(kopexa.install_link("42", state=odd)).query)) == {"state": odd}


@pytest.mark.parametrize("state", ["", "s" * 21, "s" * 501, "s" * 30 + " ", "s" * 30 + "\n", 5])
def test_a_state_kopexa_refuses(state):
    with pytest.raises(kopexa.InvalidInputError) as caught:
        kopexa.install_link("42", state=state)
    assert caught.value.field == "state"


@pytest.mark.parametrize("installation", ["", "a/b", "a&b", 5])
def test_a_link_to_no_installation(installation):
    with pytest.raises(kopexa.InvalidInputError):
        kopexa.install_link("42", state=STATE, installation_id=installation)


def test_the_three_returns():
    full = f"?installation_id=i&setup_action=configure&setup_code=ksc_1&state={STATE}"
    found = kopexa.read_setup(full, state=STATE)
    assert found == kopexa.SetupReturn("i", "configure", "ksc_1")
    assert "ksc_1" not in repr(found)
    # Opened inside Kopexa, also while another visit is under way.
    for kept in (None, STATE):
        found = kopexa.read_setup("installation_id=i&setup_action=update", state=kept)
        assert found == kopexa.SetupReturn("i", "update", None)
    with pytest.raises(kopexa.SetupUnavailableError):
        kopexa.read_setup({"installation_id": "i", "state": STATE}, state=STATE)


@pytest.mark.parametrize(
    "query",
    [
        f"installation_id=i&setup_code=ksc_1&state={'x' * 43}",
        "installation_id=i&setup_code=ksc_1",
        "installation_id=i&setup_code=ksc_1&state=",
        "installation_id=i&state=",
        f"installation_id=i&setup_code=ksc_1&state={STATE}&state={STATE}",
        f"installation_id=i&setup_code=a&setup_code=b&state={STATE}",
        f"installation_id=i&setup_code=&state={STATE}",
        f"setup_code=ksc_1&state={STATE}",
        f"installation_id=i&installation_id=j&setup_code=ksc_1&state={STATE}",
        f"installation_id=a/b&setup_code=ksc_1&state={STATE}",
        "",
    ],
)
def test_a_return_that_is_not_ours(query):
    with pytest.raises(kopexa.InvalidInputError):
        kopexa.read_setup(query, state=STATE)


@pytest.mark.parametrize("kept", [None, "", 5, "other"])
def test_the_state_of_the_address_proves_nothing(kept):
    for query in (f"installation_id=i&setup_code=c&state={STATE}", "installation_id=i&state="):
        with pytest.raises(kopexa.InvalidInputError):
            kopexa.read_setup(query, state=kept)


def test_confirmed():
    fake, found = confirm(YES)
    assert found == "inst_1"
    (call,) = fake.calls
    assert (call.method, call.path) == ("POST", "/v1/oauth/setup")
    assert call.body == {"setup_code": "ksc_1", "state": STATE}
    assert call.headers["Authorization"] == "DPoP kpi_1"
    token = call.headers["DPoP"]
    proof = verify(token, _jwk(token)).claims
    assert (proof["htm"], proof["htu"]) == ("POST", f"{API}/v1/oauth/setup")
    assert proof["ath"] == b64url(hashlib.sha256(b"kpi_1").digest())


def test_refused_means_start_again():
    fake, error = confirm(refused(400, "invalid_grant"))
    assert isinstance(error, kopexa.SetupRefusedError)
    assert (error.status, error.code, len(fake.calls)) == (400, "invalid_grant", 1)
    assert pickle.loads(pickle.dumps(error)).code == "invalid_grant"


def test_another_installation_is_a_refusal():
    _, error = confirm(answer({"installation_id": "inst_2"}))
    assert isinstance(error, kopexa.SetupRefusedError)


@pytest.mark.parametrize(
    "bad",
    [refused(500, "server_error"), refused(503, "temporarily_unavailable"), BROKEN, NEVER_SENT,
     answer(b"<html>"), answer({"installation_id": 5})],
)  # fmt: skip
def test_tried_once_more(bad):
    fake, found = confirm(bad, YES)
    assert (found, len(fake.calls)) == ("inst_1", 2)
    proofs = {call.headers["DPoP"] for call in fake.calls}
    assert len(proofs) == 2, "a proof is good for one request"
    fake, error = confirm(bad, bad, YES)
    assert isinstance(error, kopexa.SetupUnavailableError)
    assert len(fake.calls) == 2
    assert "ksc_1" not in str(error) and STATE not in str(error)


def test_the_lost_answer_used_up_the_code():
    _, error = confirm(BROKEN, refused(400, "invalid_grant"))
    assert isinstance(error, kopexa.SetupRefusedError)


def test_an_untrusted_certificate_is_not_repeated():
    fake, error = confirm(NoAnswer("no trust", sent=False, worth_repeating=False), YES)
    assert isinstance(error, kopexa.SetupUnavailableError)
    assert len(fake.calls) == 1


def test_the_limit():
    clock = FakeClock()
    fake, found = confirm(refused(429, "rate_limit_exceeded", Retry_After="3"), YES, clock=clock)
    assert (found, len(fake.calls)) == ("inst_1", 2)
    assert clock.slept[0] >= 3
    fake, error = confirm(refused(429, "rate_limit_exceeded", Retry_After="60"), YES, max_wait=5)
    assert isinstance(error, kopexa.SetupUnavailableError)
    assert (error.retry_after, len(fake.calls)) == (60, 1)
    assert pickle.loads(pickle.dumps(error)).retry_after == 60


def test_the_token_is_renewed_once():
    fake, found = confirm(refused(401, "invalid_token"), YES)
    assert (found, fake.tokens) == ("inst_1", 2)
    fake, error = confirm(refused(401, "invalid_token"), refused(401, "invalid_token"), YES)
    assert isinstance(error, kopexa.AuthenticationError)
    assert len(fake.calls) == 2


def test_other_refusals():
    _, error = confirm(refused(403, "access_denied"))
    assert isinstance(error, kopexa.PermissionDeniedError)
    _, error = confirm(refused(400, "invalid_request"))
    assert isinstance(error, kopexa.InvalidRequestError)


def test_the_installation_of_another_app():
    fake = FakeKopexa(YES)
    fake.token_answers = [refused(400, "invalid_grant")]
    with pytest.raises(kopexa.AuthenticationError):
        client(fake).confirm_setup("ksc_1", state=STATE)
    assert fake.calls == []


@pytest.mark.parametrize(("code", "state"), [("", STATE), (None, STATE), ("c", ""), ("c", None)])
def test_nothing_is_sent_without_both(code, state):
    fake = FakeKopexa(YES)
    with pytest.raises(kopexa.InvalidInputError):
        client(fake).confirm_setup(code, state=state)
    assert fake.calls == [] and fake.token_calls == []


def test_a_closed_client():
    made = client(FakeKopexa(YES))
    made.close()
    with pytest.raises(kopexa.ConfigurationError):
        made.confirm_setup("ksc_1", state=STATE)
