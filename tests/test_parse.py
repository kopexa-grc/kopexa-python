import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

import kopexa
from kopexa import _parse

NOW = 1_800_000_000.0  # Fri, 15 Jan 2027 08:00:00 GMT


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", 5.0),
        (" 5 ", 5.0),
        ("0", 0.0),
        ("Fri, 15 Jan 2027 08:00:30 GMT", 30.0),
        ("Fri, 15 Jan 2027 07:00:00 GMT", 0.0),
        ("Fri, 15 Jan 2100 07:00:00 GMT", None),
        ("", None),
        (None, None),
        ("-1", None),
        ("nan", None),
        ("inf", None),
        ("1e99", None),
        ("1.5", None),
        ("5, 7", None),
        ("٣", None),
        ("9" * 5000, None),
        ("86401", None),
    ],
)
def test_retry_after(value, expected):
    assert _parse.retry_after(value, NOW) == expected


def test_rate_limit():
    headers = {"RateLimit-Limit": "600", "RateLimit-Remaining": "0", "RateLimit-Reset": "12"}
    assert _parse.rate_limit(headers) == _parse.RateLimit(600, 0, 12.0)
    assert _parse.rate_limit({}) == _parse.RateLimit(None, None, None)
    assert _parse.rate_limit({"RateLimit-Remaining": "-3"}).remaining is None


def error(status, body, **headers):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return _parse.api_error(status, {k.replace("_", "-"): v for k, v in headers.items()}, raw, NOW)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, kopexa.InvalidRequestError),
        (401, kopexa.AuthenticationError),
        (403, kopexa.PermissionDeniedError),
        (404, kopexa.NotFoundError),
        (409, kopexa.ConflictError),
        (429, kopexa.RateLimitError),
        (500, kopexa.ServerError),
        (503, kopexa.ServerError),
        (418, kopexa.APIError),
        (302, kopexa.APIError),
    ],
)
def test_status_decides_the_class(status, kind):
    assert type(error(status, b"")) is kind


def test_everything_in_a_status_body():
    e = error(
        409,
        {
            "code": 6,
            "message": "taken",
            "details": [
                {"reason": "ALREADY_EXISTS", "metadata": {"id": "1", "n": 2}},
                {"fieldViolations": [{"field": "serial", "description": "x"}]},
            ],
        },
        Retry_After="3",
    )
    assert (e.status, e.code, e.reason, e.field) == (
        409,
        "ALREADY_EXISTS",
        "ALREADY_EXISTS",
        "serial",
    )
    assert e.metadata == {"id": "1"}
    assert e.retry_after == 3
    assert len(e.details) == 2
    assert str(e) == "ALREADY_EXISTS: taken"


def test_oauth_errors():
    e = error(400, {"error": "invalid_client", "error_description": "unknown key"})
    assert isinstance(e, kopexa.AuthenticationError)
    assert (e.code, str(e)) == ("invalid_client", "invalid_client: unknown key")


@pytest.mark.parametrize(
    ("date", "skew", "says"),
    [
        ("Fri, 15 Jan 2027 08:02:00 GMT", 120, "120 seconds behind"),
        ("Fri, 15 Jan 2027 07:58:00 GMT", -120, "120 seconds ahead of"),
        ("Fri, 15 Jan 2027 08:00:01 GMT", 1, None),
    ],
)
def test_clock_skew_is_named(date, skew, says):
    e = error(400, {"error": "invalid_client"}, Date=date)
    assert e.clock_skew == skew
    assert (says in str(e)) if says else ("clock" not in str(e))


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html><body>Bad Gateway</body></html>",
        b'{"code": 3, "mess',
        b"\xff\xfe\x00",
        b"[1, 2]",
        b"null",
        b"[" * 100_000,
        b'{"code": "x", "message": 3, "details": 7}',
        b'{"code": true, "details": [3, {"reason": 4, "fieldViolations": {}}]}',
        b'{"details": [{"reason": "A", "metadata": 1}, {"fieldViolations": [1]}]}',
        b'{"message": "\\ud800"}',
    ],
)
def test_strange_bodies(body):
    e = error(502, body)
    assert isinstance(e, kopexa.ServerError)
    assert len(str(e)) < 300
    str(e).encode()


def test_a_message_never_repeats_a_secret():
    e = error(500, b"token kpi_abc.def kpx_12345 eyJhbGci.eyJpc3Mi.c2ln end")
    assert str(e) == "HTTP 500: token [removed] [removed] [removed] end"


@given(
    st.integers(300, 599),
    st.dictionaries(
        st.sampled_from(["Retry-After", "Date", "RateLimit-Reset", "RateLimit-Remaining"]),
        st.text(),
    ),
    st.binary()
    | st.recursive(
        st.none() | st.booleans() | st.integers() | st.text(),
        lambda x: (
            st.lists(x)
            | st.dictionaries(
                st.sampled_from(
                    ["code", "message", "details", "error", "reason", "metadata", "fieldViolations"]
                ),
                x,
            )
        ),
    ).map(lambda v: json.dumps(v).encode()),
)
def test_nothing_an_answer_holds_breaks_the_parser(status, headers, body):
    e = _parse.api_error(status, headers, body, NOW)
    assert isinstance(e, kopexa.APIError)
    assert e.retry_after is None or 0 <= e.retry_after <= _parse.MAX_SECONDS
    _parse.rate_limit(headers)
