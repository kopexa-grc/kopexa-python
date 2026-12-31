"""Webhooks: who signed them, for whom, when, and with which key."""

import base64
import hashlib
import json
import pickle
import threading
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from support import API, BROKEN, FakeClock, FakeKopexa, answer

import kopexa
from kopexa import Webhooks

OLD, NEW = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
MESSAGE = {
    "specversion": "1.0",
    "id": "ev1",
    "type": "com.kopexa.asset.updated",
    "source": "https://api.kopexa.com/v1/spaces/sp1",
    "subject": "spaces/sp1/assets/as1",
    "time": "2026-12-23T22:40:34.123456789Z",
    "datacontenttype": "application/json",
    "data": {
        "installation": "in1",
        "changedFields": ["criticality", "owner"],
        "actor": {"type": "USER", "id": "u1"},
    },
}
BODY = json.dumps(MESSAGE).encode()


def jwk(key, **changes):
    x = base64.urlsafe_b64encode(key.public_key().public_bytes_raw()).rstrip(b"=").decode()
    return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": "k", **changes}


def key_set(*keys):
    return answer({"keys": [jwk(key) for key in keys]})


def signature(key, message_id, timestamp, body, app_id):
    digest = hashlib.sha256(f"{app_id}.{message_id}.{timestamp}.".encode() + body).digest()
    return "v2a," + base64.b64encode(key.sign(digest)).decode()


class Receiver:
    def __init__(self, monkeypatch, *answers):
        self.clock = FakeClock()
        self.kopexa = FakeKopexa(*answers)
        monkeypatch.setattr("kopexa.webhooks.HTTP", lambda **_: self.kopexa)
        self.webhooks = Webhooks(app_id="42", api_url=API, clock=self.clock)

    def headers(self, key=OLD, *, message_id="ev1", body=BODY, app_id="42", age=0):
        timestamp = str(int(self.clock.now) - age)
        return {
            "webhook-id": message_id,
            "webhook-timestamp": timestamp,
            "webhook-signature": signature(key, message_id, timestamp, body, app_id),
        }

    def verify(self, key=OLD, *, body=BODY, change=None, **signed):
        return self.webhooks.verify(
            body, {**self.headers(key, body=body, **signed), **(change or {})}
        )


@pytest.fixture
def receiver(monkeypatch):
    return Receiver(monkeypatch, lambda _: key_set(OLD))


def test_a_message_of_kopexa(receiver):
    event = receiver.verify()
    assert event == kopexa.WebhookEvent(
        id="ev1",
        type="com.kopexa.asset.updated",
        resource="spaces/sp1/assets/as1",
        space="spaces/sp1",
        time=datetime(2026, 12, 23, 22, 40, 34, 123456, tzinfo=UTC),
        installation_id="in1",
        changed_fields=("criticality", "owner"),
        actor_type="USER",
        actor_id="u1",
    )
    assert pickle.loads(pickle.dumps(event)) == event
    [call] = receiver.kopexa.calls
    assert (call.method, call.path) == ("GET", "/.well-known/webhook-jwks.json")


def test_the_example_of_the_specification(receiver):
    """Kopexa's server is tested with the same one."""
    key = Ed25519PrivateKey.from_private_bytes(
        base64.b64decode("4uKPjji/dhB8w6GW3YYDnIMYvXcdHrvH6lidTr4Z+EY=")
    )
    receiver.kopexa.answers = [key_set(key)]
    receiver.clock.now = 1674087231
    receiver.webhooks._app_id = "ep_2fVZdC8Kx9TR4ZoCqHWt3NnLgRb"
    event = receiver.webhooks.verify(
        b'{"type":"contact.created","timestamp":"2022-11-03T20:26:10.344522Z",'
        b'"data":{"id":"1f81eb52-5198-4599-803e-771906343485"}}',
        {
            "webhook-id": "msg_2KWPBgLlAfxdpx2AI54pPJ85f4W",
            "webhook-timestamp": "1674087231",
            "webhook-signature": "v2a,kG9XaxZjAEpKB8KeQQb5G1Xp73YH5Rf5gxoWe7cg1kYMiyspdtZXe9w+"
            "dAwKeOurAwxfqmlOG/QR4m9s37DzAg==",
        },
    )
    assert event.type == "contact.created"


@pytest.mark.parametrize(
    "wrong",
    [
        {"key": NEW},
        {"app_id": "43"},
        {"age": 301},
        {"age": -301},
        {"change": {"webhook-id": "ev2"}},
        {"change": {"webhook-id": ""}},
        {"message_id": "a.b"},
        {"message_id": "ä"},
        {"change": {"webhook-timestamp": "1800000001"}},
        {"change": {"webhook-timestamp": "\u0661"}},
        {"change": {"webhook-timestamp": "-5"}},
        {"change": {"webhook-timestamp": "9" * 5000}},
        {"change": {"webhook-signature": ""}},
        {"change": {"webhook-signature": None}},
        {"change": {"webhook-signature": "v2a,"}},
        {"change": {"webhook-signature": "v2a,!!!!"}},
        {"change": {"webhook-signature": "v2a,ä"}},
        {"change": {"webhook-signature": "v2a," + base64.b64encode(bytes(64)).decode()}},
        {"change": {"webhook-signature": "v1," + base64.b64encode(bytes(32)).decode()}},
    ],
)
def test_refused(receiver, wrong):
    with pytest.raises(kopexa.WebhookRefusedError):
        receiver.verify(**wrong)


def test_a_changed_body(receiver):
    headers = receiver.headers()
    with pytest.raises(kopexa.WebhookRefusedError):
        receiver.webhooks.verify(BODY.replace(b"as1", b"as2"), headers)


@pytest.mark.parametrize("age", [300, -300])
def test_clocks_may_differ(receiver, age):
    assert receiver.verify(age=age).id == "ev1"


def test_obvious_forgeries_ask_nobody(receiver):
    for headers in ({}, {**receiver.headers(), "webhook-timestamp": "1"}):
        with pytest.raises(kopexa.WebhookRefusedError):
            receiver.webhooks.verify(BODY, headers)
    assert receiver.kopexa.calls == []


def test_names_of_headers_in_any_case(receiver):
    headers = {name.title(): value for name, value in receiver.headers().items()}
    assert receiver.webhooks.verify(BODY, headers).id == "ev1"
    assert receiver.webhooks.verify(bytearray(BODY), headers).id == "ev1"


def test_several_signatures(receiver):
    good = receiver.headers()["webhook-signature"]
    other = receiver.headers(NEW)["webhook-signature"]
    assert receiver.verify(change={"webhook-signature": f"v1,abc {other}  {good}"}).id == "ev1"
    many = " ".join([other] * 10 + [good])
    with pytest.raises(kopexa.WebhookRefusedError):
        receiver.verify(change={"webhook-signature": many})


@pytest.mark.parametrize("body", [BODY.decode(), MESSAGE, None])
def test_only_the_raw_body(receiver, body):
    with pytest.raises(kopexa.InvalidInputError):
        receiver.webhooks.verify(body, receiver.headers())


@pytest.mark.parametrize("body", [b"", b"[]", b"no", b"\xff", b"[" * 100_000])
def test_signed_but_no_event(receiver, body):
    with pytest.raises(kopexa.WebhookRefusedError):
        receiver.verify(body=body)


def test_what_a_later_kopexa_may_send(receiver):
    empty = receiver.verify(body=b"{}")
    assert (empty.id, empty.type, empty.time, empty.changed_fields) == ("ev1", "", None, ())
    odd = {
        "type": 5,
        "subject": "x",
        "time": "2026-12-23",
        "data": {"changedFields": [1, "a"], "actor": 3},
    }
    event = receiver.verify(body=json.dumps(odd).encode())
    assert (event.type, event.space, event.changed_fields) == ("", "", ("a",))
    assert event.time == datetime(2026, 12, 23, tzinfo=UTC)
    system = {**MESSAGE, "new": 1, "data": {"installation": "in1", "actor": {"type": "SYSTEM"}}}
    event = receiver.verify(body=json.dumps(system).encode())
    assert (event.actor_type, event.actor_id, event.changed_fields) == ("SYSTEM", "", ())


def test_keys_are_kept_and_renewed(receiver):
    for _ in range(3):
        receiver.verify()
    assert len(receiver.kopexa.calls) == 1
    receiver.clock.now += 300
    receiver.verify()
    assert len(receiver.kopexa.calls) == 2


def test_a_new_key_works_at_once(receiver):
    receiver.verify()
    receiver.clock.now += 60
    receiver.kopexa.answers = [lambda _: key_set(OLD, NEW)]
    assert receiver.verify(NEW).id == "ev1"
    assert receiver.verify(OLD).id == "ev1"
    assert len(receiver.kopexa.calls) == 2


def test_a_key_taken_away_ends(receiver):
    receiver.verify()
    receiver.kopexa.answers = [lambda _: key_set(NEW)]
    receiver.clock.now += 300
    with pytest.raises(kopexa.WebhookRefusedError):
        receiver.verify(OLD)


def test_forgeries_do_not_flood_kopexa(receiver):
    receiver.verify()
    for _ in range(50):
        with pytest.raises(kopexa.WebhookRefusedError):
            receiver.verify(NEW)
    assert len(receiver.kopexa.calls) == 1
    receiver.clock.now += 30
    for _ in range(50):
        with pytest.raises(kopexa.WebhookRefusedError):
            receiver.verify(NEW)
    assert len(receiver.kopexa.calls) == 2


@pytest.mark.parametrize(
    "failure",
    [
        BROKEN,
        answer({}, 503),
        answer({"keys": [jwk(OLD)]}, 302),
        answer(b"<html>"),
        answer(b"[]"),
        answer({"keys": 5}),
        answer({"keys": []}),
        answer(
            {"keys": [5, jwk(OLD, kty="RSA"), jwk(OLD, x=5), jwk(OLD, x="AA"), jwk(OLD, x="ä")]}
        ),
    ],
)
def test_without_keys(receiver, failure):
    receiver.kopexa.answers = [lambda _: failure]
    for _ in range(3):
        with pytest.raises(kopexa.WebhookUnavailableError):
            receiver.verify()
    assert len(receiver.kopexa.calls) == 1
    receiver.kopexa.answers = [lambda _: key_set(OLD)]
    receiver.clock.now += 30
    assert receiver.verify().id == "ev1"


def test_keys_outlive_a_short_failure(receiver):
    receiver.verify()
    receiver.kopexa.answers = [lambda _: BROKEN]
    receiver.clock.now += 3599
    assert receiver.verify().id == "ev1"
    with pytest.raises(kopexa.WebhookUnavailableError):
        receiver.verify(NEW)  # perhaps a new key: Kopexa shall try again
    receiver.clock.now += 1
    with pytest.raises(kopexa.WebhookUnavailableError):
        receiver.verify()


def test_many_threads_load_once(receiver):
    results = []
    headers = receiver.headers()
    threads = [
        threading.Thread(target=lambda: results.append(receiver.webhooks.verify(BODY, headers).id))
        for _ in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["ev1"] * 20
    assert len(receiver.kopexa.calls) == 1


def test_a_hanging_kopexa_is_asked_once(receiver):
    def hang(_):
        receiver.clock.now += 60
        return BROKEN

    receiver.kopexa.answers = [hang]
    for _ in range(3):
        with pytest.raises(kopexa.WebhookUnavailableError):
            receiver.verify()
    assert len(receiver.kopexa.calls) == 1


def test_nobody_waits_while_there_are_keys(receiver):
    receiver.verify()
    receiver.clock.now += 300
    results = []

    def during_the_request(_):
        other = threading.Thread(target=lambda: results.append(receiver.verify().id), daemon=True)
        other.start()
        other.join(5)
        return key_set(OLD)

    receiver.kopexa.answers = [during_the_request]
    receiver.verify()
    assert results == ["ev1"]


def test_a_fork_while_keys_load(receiver):
    receiver.webhooks._lock.acquire()
    receiver.webhooks._asked = receiver.clock.monotonic()
    kopexa.webhooks._after_fork()
    assert receiver.verify().id == "ev1"


@pytest.mark.parametrize(
    "options",
    [
        {"app_id": ""},
        {"app_id": 42},
        {"app_id": "4.2"},
        {"api_url": "http://api.kopexa.com"},
        {"timeout": 5},
        {"proxies": {"https": "x"}},
        {"ca_bundle": ""},
    ],
)
def test_wrong_settings(options):
    with pytest.raises(kopexa.ConfigurationError):
        Webhooks(**{"app_id": "42", **options})


def test_its_repr():
    assert repr(Webhooks(app_id="42")) == "<Webhooks of app 42>"
