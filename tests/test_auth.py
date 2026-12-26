import hashlib
import threading

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from joserfc import jwt
from joserfc.jwk import OKPKey
from support import API, KEY, NEVER_SENT, FakeClock, FakeKopexa, answer, client

import kopexa
from kopexa import AppKey
from kopexa._clock import Budget
from kopexa.keys import b64url


def verify(token, key):
    return jwt.decode(token, OKPKey.import_key(key), algorithms=["EdDSA"])


def pem(key, password=None):
    encryption = (
        serialization.BestAvailableEncryption(password)
        if password
        else serialization.NoEncryption()
    )
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
    )


def test_the_token_request():
    fake, clock = FakeKopexa(), FakeClock()
    client(fake, clock).spaces.list_page()
    [request] = fake.token_calls
    form = request.body
    assert form["grant_type"] == "client_credentials"
    assert form["installation_id"] == "inst_1"
    assert form["client_assertion_type"].endswith("jwt-bearer")

    assertion = verify(form["client_assertion"], KEY.public_jwk)
    assert assertion.header == {"alg": "EdDSA", "typ": "JWT", "kid": KEY.key_id}
    claims = assertion.claims
    assert claims["iss"] == claims["sub"] == "42"
    assert claims["aud"] == API + "/v1/oauth/token"
    assert claims["exp"] - claims["iat"] == 60

    proof = verify(request.headers["DPoP"], _jwk(request.headers["DPoP"]))
    assert proof.header["typ"] == "dpop+jwt"
    assert "d" not in proof.header["jwk"]
    assert (proof.claims["htm"], proof.claims["htu"]) == ("POST", API + "/v1/oauth/token")
    assert "ath" not in proof.claims


def _jwk(token):
    from joserfc.jws import extract_compact

    return extract_compact(token.encode()).headers()["jwk"]


def test_the_proof_of_a_call():
    fake = FakeKopexa()
    client(fake).assets.list_page("1", filter="a b", page_size=5)
    [request] = fake.calls
    assert request.headers["Authorization"] == "DPoP kpi_1"
    token = request.headers["DPoP"]
    claims = verify(token, _jwk(token)).claims
    assert claims["htm"] == "GET"
    assert claims["htu"] == API + "/v1/spaces/1/assets"  # without the query
    assert claims["ath"] == b64url(hashlib.sha256(b"kpi_1").digest())
    assert _jwk(token) == _jwk(fake.token_calls[0].headers["DPoP"])


def test_every_call_has_its_own_proof():
    fake = FakeKopexa()
    c = client(fake)
    c.spaces.list_page()
    c.spaces.list_page()
    ids = [verify(r.headers["DPoP"], _jwk(r.headers["DPoP"])).claims["jti"] for r in fake.calls]
    assert len(set(ids)) == 2


def test_renewed_a_minute_before_the_end():
    fake, clock = FakeKopexa(), FakeClock()
    c = client(fake, clock)
    c.spaces.list_page()
    clock.now += 539
    c.spaces.list_page()
    assert fake.tokens == 1
    clock.now += 1
    c.spaces.list_page()
    assert fake.tokens == 2


def test_a_wall_clock_set_back_does_not_matter():
    fake, clock = FakeKopexa(), FakeClock()
    c = client(fake, clock)
    c.spaces.list_page()
    clock.time = lambda: 0.0
    c.spaces.list_page()
    assert fake.tokens == 1


def test_a_short_lifetime_still_allows_a_call():
    fake = FakeKopexa()
    fake.token_answers = [answer({"access_token": "kpi_short", "expires_in": 10})]
    client(fake).spaces.list_page()
    assert fake.calls[0].headers["Authorization"] == "DPoP kpi_short"


def together(count, work):
    """Runs work in threads that start at the same moment."""
    gate, results = threading.Barrier(count), []

    def run():
        gate.wait()
        try:
            results.append(work())
        except Exception as e:
            results.append(e)

    threads = [threading.Thread(target=run) for _ in range(count)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert len(results) == count
    return results


def slow_tokens(fake, seconds=0.05):
    send = fake.send

    def slow(method, url, **kwargs):
        if url.endswith("/token"):
            threading.Event().wait(seconds)
        return send(method, url, **kwargs)

    fake.send = slow


def test_twenty_threads_ask_once():
    fake = FakeKopexa()
    slow_tokens(fake)
    c = client(fake)
    together(20, c.spaces.list_page)
    assert len(fake.token_calls) == 1


def test_waiting_threads_share_a_failure():
    fake = FakeKopexa()
    fake.token_answers = [answer({"error": "invalid_client"}, 401) for _ in range(20)]
    slow_tokens(fake, 0.3)
    c = client(fake)
    results = together(20, c.spaces.list_page)
    assert all(isinstance(r, kopexa.AuthenticationError) for r in results)
    assert len(fake.token_calls) == 1
    assert len({id(r) for r in results}) == 20  # each thread gets its own
    fake.token_answers = []
    c.spaces.list_page()  # and the next call may try again


def test_an_old_token_does_not_throw_out_the_new_one():
    fake = FakeKopexa()
    c = client(fake)
    c.spaces.list_page()
    auth = c._transport.auth
    auth.invalidate("kpi_0")
    assert auth.current() == "kpi_1"
    auth.invalidate("kpi_1")
    assert auth.current() is None


@pytest.mark.parametrize(
    "bad",
    [
        answer({"error": "slow"}, 503),
        answer(b"<html>", 502),
        answer(b"<html>", 200),
        answer({"access_token": 5, "expires_in": 600}),
        answer({"access_token": "a\r\nb", "expires_in": 600}),
        answer({"access_token": "kpi_x", "expires_in": True}),
        answer({"access_token": "kpi_x", "expires_in": 0}),
        NEVER_SENT,
    ],
)
def test_the_token_request_is_repeated_with_a_new_assertion(bad):
    fake, clock = FakeKopexa(), FakeClock()
    fake.token_answers = [bad]
    client(fake, clock).spaces.list_page()
    first, second = fake.token_calls
    assert first.body["client_assertion"] != second.body["client_assertion"]
    assert first.headers["DPoP"] != second.headers["DPoP"]
    assert clock.slept == [0.5]


def test_the_token_request_gives_up():
    fake = FakeKopexa()
    fake.token_answers = [answer(b"", 503)] * 9
    with pytest.raises(kopexa.ServerError):
        client(fake).spaces.list_page()
    assert len(fake.token_calls) == 4
    fake.token_answers = [answer(b"<html>")] * 9
    with pytest.raises(kopexa.ConnectionError):
        client(fake).spaces.list_page()


def test_an_untrusted_certificate_is_not_repeated():
    from kopexa._http import NoAnswer

    fake = FakeKopexa()
    fake.token_answers = [NoAnswer("the TLS certificate", sent=False, worth_repeating=False)] * 2
    with pytest.raises(kopexa.ConnectionError, match="certificate"):
        client(fake).spaces.list_page()
    assert len(fake.token_calls) == 1


def test_the_token_limit_is_waited_for():
    fake, clock = FakeKopexa(), FakeClock()
    fake.token_answers = [answer({"error": "slow_down"}, 429, Retry_After="2")] * 6
    client(fake, clock).spaces.list_page()
    assert clock.slept == [2.25] * 6


def test_the_token_limit_beyond_max_wait():
    fake, clock = FakeKopexa(), FakeClock()
    fake.token_answers = [answer({"error": "slow_down"}, 429, Retry_After="500")]
    with pytest.raises(kopexa.RateLimitError) as caught:
        client(fake, clock).spaces.list_page()
    assert caught.value.retry_after == 500
    assert clock.slept == []


def test_a_refused_login_is_not_repeated():
    fake = FakeKopexa()
    fake.token_answers = [
        answer({"error": "invalid_client"}, 401, Date="Fri, 15 Jan 2027 09:00:00 GMT")
    ]
    with pytest.raises(kopexa.AuthenticationError, match="clock of this machine") as caught:
        client(fake).spaces.list_page()
    assert caught.value.clock_skew == 3600
    assert len(fake.token_calls) == 1


def test_wrong_keys_are_refused_without_naming_them():
    ed = ed25519.Ed25519PrivateKey.generate()
    cases = {
        "encrypted": pem(ed, b"secret"),
        "not an Ed25519": pem(rsa.generate_private_key(65537, 2048)),
        "not an Ed25519 key": pem(ec.generate_private_key(ec.SECP256R1())),
        "PEM form": pem(ed).replace(b"\nM", b"\nc2VjcmV0"),
        "neither": 5,
    }
    for says, key in cases.items():
        with pytest.raises(kopexa.ConfigurationError, match=says) as caught:
            client(FakeKopexa(), private_key=key)
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None
        assert "c2VjcmV0" not in str(caught.value)


def test_every_form_of_a_key():
    ed = ed25519.Ed25519PrivateKey.generate()
    for form in (ed, pem(ed), pem(ed).decode(), AppKey(ed)):
        assert AppKey.load(form).key_id == AppKey(ed).key_id
    assert AppKey.load(AppKey(ed).private_pem).fingerprint == AppKey(ed).fingerprint


def test_the_key_id_is_the_rfc_7638_thumbprint():
    assert KEY.key_id == OKPKey.import_key(KEY.public_jwk).thumbprint()


def test_key_id_and_fingerprint_as_kopexa_makes_them():
    # RFC 8037 appendix A.3 names the thumbprint of this key.
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    key = AppKey(ed25519.Ed25519PrivateKey.from_private_bytes(seed))
    assert key.key_id == "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"
    assert key.fingerprint.startswith("SHA256:")
    assert not key.fingerprint.endswith("=")


def test_budget():
    clock = FakeClock()
    budget = Budget(clock, 10)
    assert budget.wait(6)
    assert not budget.wait(5)
    assert budget.wait(3, spread=0.5)
    assert budget.wait(0.75, spread=0.5)  # never more than what is left
    assert clock.slept == [6, 3.25, 0.75]
