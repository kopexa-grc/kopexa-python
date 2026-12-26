import logging
import pickle
from datetime import UTC, datetime

import pytest
from support import BROKEN, KEY, NEVER_SENT, FakeClock, FakeKopexa, answer, client, refusal

import kopexa
from kopexa import _parse
from kopexa._http import NoAnswer

NAME = "spaces/1/assets/2"
CALLS = {
    "read": lambda c: c.assets.get(NAME),
    "update": lambda c: c.assets.update(NAME, {"serial": "x"}),
    "delete": lambda c: c.assets.delete(NAME),
    "batch": lambda c: list(c.assets.batch_upsert("1", [{"displayName": "x"}])),
    "create": lambda c: c.assets.create("1", {"displayName": "x"}),
    "action": lambda c: c.vendors.archive("spaces/1/vendors/2"),
}
REPEATABLE = ["read", "update", "delete", "batch"]
ONCE = ["create", "action"]
FINE = answer({"name": NAME, "results": [{"outcome": "UPSERT_OUTCOME_CREATED"}]})

SAFE = [  # Kopexa did nothing: every call may be repeated
    NEVER_SENT,
    refusal(503, 14),
]
UNCERTAIN = [
    BROKEN,
    answer(b"<html>", 500),
    answer(b"<html>", 502),
    answer(b"<html>", 503),
    answer(b"<html>", 504),
    answer(b"<html>welcome to the guest wifi", 200),
    answer(b"", 200),
    answer(b'{"name": "spa', 200),
]


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("bad", SAFE)
def test_repeated_when_nothing_happened(call, bad):
    fake, clock = FakeKopexa(bad, FINE), FakeClock()
    CALLS[call](client(fake, clock))
    assert len(fake.calls) == 2
    assert clock.slept == [0.5]


@pytest.mark.parametrize("call", REPEATABLE)
@pytest.mark.parametrize("bad", UNCERTAIN)
def test_repeated_when_twice_is_as_good_as_once(call, bad):
    fake = FakeKopexa(bad, FINE)
    CALLS[call](client(fake))
    assert len(fake.calls) == 2


@pytest.mark.parametrize("call", ONCE)
@pytest.mark.parametrize("bad", UNCERTAIN)
def test_repeated_with_the_same_key(call, bad):
    fake = FakeKopexa(bad, FINE)
    CALLS[call](client(fake))
    first, second = (c.headers["Idempotency-Key"] for c in fake.calls)
    assert first == second


@pytest.mark.parametrize("call", ONCE)
@pytest.mark.parametrize("bad", UNCERTAIN)
def test_uncertain_when_no_attempt_gets_an_answer(call, bad):
    # The caller's next attempt would have another key.
    fake = FakeKopexa(*[bad] * 4)
    with pytest.raises(kopexa.UncertainError, match="nobody knows") as caught:
        CALLS[call](client(fake))
    assert len(fake.calls) == 4
    assert caught.value.status == getattr(bad, "status", None)


def test_every_write_has_a_key_of_its_own():
    writes = [call for call in CALLS if call not in ("read", "batch")]
    fake = FakeKopexa(*[FINE] * len(writes))
    c = client(fake)
    for call in writes:
        CALLS[call](c)
    assert len({made.headers["Idempotency-Key"] for made in fake.calls}) == len(writes)


@pytest.mark.parametrize("call", ["read", "batch"])
def test_reads_and_batches_have_no_key(call):
    fake = FakeKopexa(FINE)
    CALLS[call](client(fake))
    assert "Idempotency-Key" not in fake.calls[0].headers


def test_waits_for_the_first_attempt_to_end():
    running = refusal(409, 10, "IDEMPOTENCY_KEY_IN_USE")
    fake = FakeKopexa(BROKEN, running, FINE)
    CALLS["create"](client(fake))
    assert len(fake.calls) == 3
    with pytest.raises(kopexa.UncertainError):
        CALLS["create"](client(FakeKopexa(BROKEN, *[running] * 3)))


@pytest.mark.parametrize("call", CALLS)
def test_a_repeated_call_is_signed_anew(call):
    fake = FakeKopexa(NEVER_SENT, FINE)
    CALLS[call](client(fake))
    first, second = fake.calls
    assert first.headers["DPoP"] != second.headers["DPoP"]
    assert (first.body, first.params) == (second.body, second.params)


@pytest.mark.parametrize("call", CALLS)
def test_a_refused_token_is_renewed_once(call):
    fake = FakeKopexa(refusal(401, 16), FINE)
    CALLS[call](client(fake))
    assert [r.headers["Authorization"] for r in fake.calls] == ["DPoP kpi_1", "DPoP kpi_2"]

    fake = FakeKopexa(refusal(401, 16), refusal(401, 16), FINE)
    with pytest.raises(kopexa.AuthenticationError):
        CALLS[call](client(fake))
    assert len(fake.calls) == 2


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("status", [400, 403, 404, 409, 302, 501])
def test_a_refusal_is_final(call, status):
    fake = FakeKopexa(refusal(status, 9, "WHY", "serial"))
    with pytest.raises(kopexa.APIError) as caught:
        CALLS[call](client(fake))
    assert (caught.value.status, caught.value.reason) == (status, "WHY")
    assert len(fake.calls) == 1


def test_gives_up_after_max_attempts():
    fake, clock = FakeKopexa(*[answer(b"", 502)] * 9), FakeClock()
    with pytest.raises(kopexa.ServerError):
        CALLS["read"](client(fake, clock))
    assert clock.slept == [0.5, 1.0, 2.0]
    assert len(fake.calls) == 4

    fake = FakeKopexa(NEVER_SENT)
    with pytest.raises(kopexa.ConnectionError):
        CALLS["read"](client(fake, max_attempts=1))


def test_a_write_that_never_got_through_is_no_uncertain_one():
    with pytest.raises(kopexa.ConnectionError):
        CALLS["create"](client(FakeKopexa(*[NEVER_SENT] * 4)))


def test_a_write_that_got_lost_stays_uncertain():
    # The last attempt never left, but the first one may have worked.
    fake = FakeKopexa(BROKEN, NEVER_SENT, NEVER_SENT, NEVER_SENT)
    with pytest.raises(kopexa.UncertainError):
        CALLS["update"](client(fake))
    fake = FakeKopexa(BROKEN, NEVER_SENT, NEVER_SENT, NEVER_SENT)
    with pytest.raises(kopexa.ConnectionError):
        CALLS["read"](client(fake))


def test_gone_after_an_uncertain_delete_is_done():
    CALLS["delete"](client(FakeKopexa(BROKEN, refusal(404, 5))))
    with pytest.raises(kopexa.NotFoundError):
        CALLS["delete"](client(FakeKopexa(refusal(404, 5))))
    with pytest.raises(kopexa.NotFoundError):
        CALLS["delete"](client(FakeKopexa(NEVER_SENT, refusal(404, 5))))


def test_a_certificate_problem_is_not_repeated():
    fake = FakeKopexa(NoAnswer("the TLS certificate is not trusted", False, False), FINE)
    with pytest.raises(kopexa.ConnectionError, match="certificate"):
        CALLS["read"](client(fake))


@pytest.mark.parametrize(
    ("headers", "waits"),
    [
        ({"Retry_After": "7"}, 7.25),
        ({"RateLimit_Reset": "9"}, 9.25),
        ({"Retry_After": "7", "RateLimit_Reset": "9"}, 7.25),
        ({"Retry_After": "soon"}, 1.25),
        ({"Retry_After": "0"}, 1.25),
        ({}, 1.25),
    ],
)
def test_waits_as_long_as_kopexa_says(headers, waits):
    for call in CALLS.values():
        fake, clock = FakeKopexa(refusal(429, 8, **headers), FINE), FakeClock()
        call(client(fake, clock))
        assert clock.slept == [waits]


def test_the_limit_does_not_use_up_attempts():
    fake = FakeKopexa(*[refusal(429, 8, Retry_After="1")] * 10, FINE)
    CALLS["create"](client(fake))
    assert len(fake.calls) == 11


def test_waits_before_kopexa_has_to_refuse():
    used_up = answer({}, RateLimit_Limit="600", RateLimit_Remaining="0", RateLimit_Reset="30")
    fake, clock = FakeKopexa(used_up, FINE), FakeClock()
    c = client(fake, clock)
    CALLS["read"](c)
    assert clock.slept == []
    CALLS["read"](c)
    assert clock.slept == [30.25]


def test_an_answer_without_headers_does_not_lift_the_wait():
    used_up = answer({}, RateLimit_Remaining="0", RateLimit_Reset="30")
    clock = FakeClock()
    c = client(FakeKopexa(), clock)
    c._transport._limiter.update(_parse.rate_limit(used_up.headers))
    c._transport._limiter.update(_parse.rate_limit({}))
    CALLS["read"](c)
    assert clock.slept == [30.25]


def test_longer_than_max_wait_is_told_at_once():
    fake, clock = FakeKopexa(refusal(429, 8, Retry_After="50")), FakeClock()
    with pytest.raises(kopexa.RateLimitError) as caught:
        CALLS["read"](client(fake, clock, max_wait=20))
    assert caught.value.retry_after == 50
    assert clock.slept == []


def test_max_wait_counts_all_waits_of_a_call():
    fake, clock = FakeKopexa(*[refusal(429, 8, Retry_After="50")] * 5), FakeClock()
    with pytest.raises(kopexa.RateLimitError):
        CALLS["read"](client(fake, clock))
    assert clock.slept == [50.25, 50.25]


def test_a_closed_client():
    fake = FakeKopexa()
    c = client(fake)
    with c:
        c.spaces.list_page()
    c.close()
    assert fake.revoked == ["kpi_1"]
    assert fake.closed
    with pytest.raises(kopexa.ConfigurationError, match="closed"):
        c.spaces.list_page()


def test_nothing_to_give_back():
    fake = FakeKopexa()
    client(fake).close()
    assert fake.revoked == []


def test_the_query():
    fake = FakeKopexa()
    client(fake).assets.list_page(
        "1", kinds=["HARDWARE", "X_A"], updated_after=datetime(2027, 1, 2, tzinfo=UTC), page_size=5
    )
    assert fake.calls[0].params == [
        ("kinds", "HARDWARE"),
        ("kinds", "X_A"),
        ("updatedAfter", "2027-01-02T00:00:00+00:00"),
        ("pageSize", "5"),
    ]
    with pytest.raises(kopexa.InvalidInputError, match="time zone"):
        client(fake).assets.list_page("1", updated_after=datetime(2027, 1, 2))


@pytest.mark.parametrize("value", [float("nan"), {1, 2}, object(), datetime(2027, 1, 1)])
def test_what_json_cannot_hold(value):
    fake = FakeKopexa()
    with pytest.raises(kopexa.InvalidInputError):
        client(fake).assets.create("1", {"displayName": "x", "fields": {"a": value}})
    loop = {}
    loop["loop"] = loop
    with pytest.raises(kopexa.InvalidInputError):
        client(fake).assets.create("1", {"displayName": "x", "fields": loop})
    assert fake.calls == []


@pytest.mark.parametrize(
    "options",
    [
        {"app_id": None},
        {"app_id": "4x"},
        {"installation_id": "a b"},
        {"private_key": None},
        {"app_id": 42},
        {"installation_id": None},
        {"max_attempts": None},
        {"max_wait": "5"},
        {"timeout": 0},
        {"timeout": (0, 5)},
        {"timeout": 5},
        {"ca_bundle": ""},
        {"ca_bundle": False},
        {"proxies": {"https": 5}},
        {"max_attempts": 0},
        {"max_wait": -1},
    ],
)
def test_settings_that_cannot_work(options):
    with pytest.raises(kopexa.ConfigurationError):
        client(FakeKopexa(), **options)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.kopexa.com",
        "api.kopexa.com",
        "",
        "https://a.test/v1",
        "https://u:p@a.test",
        "https://a.test:x",
        5,
        None,
    ],
)
def test_addresses_that_cannot_work(url):
    with pytest.raises(kopexa.ConfigurationError) as caught:
        kopexa.Kopexa(app_id="1", installation_id="i", private_key=KEY, api_url=url)
    assert "u:p" not in str(caught.value)


def test_addresses_that_work():
    for url in (
        "http://localhost:8080",
        "http://127.0.0.1:1",
        "https://a.test/",
        "https://A.test:8443",
        "https://[::1]:8443",
    ):
        kopexa.Kopexa(app_id="1", installation_id="i", private_key=KEY, api_url=url)


def test_a_client_keeps_its_secrets(caplog):
    caplog.set_level(logging.DEBUG)
    c = client(FakeKopexa())
    c.spaces.list_page()
    assert repr(c) == "<Kopexa app 42 at https://api.example.test>"
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(c)
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(kopexa.AppKey.generate())
