"""One test per bug that was found once, so that it stays away."""

import datetime
import signal
import socket
import ssl
import struct
import threading

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from support import BROKEN, KEY, FakeClock, FakeKopexa, answer, client, refusal

import kopexa
from kopexa._clock import Budget

NAME = "spaces/1/assets/2"


def app(**options):
    options = {
        "app_id": "1",
        "installation_id": "i",
        "private_key": KEY,
        "clock": FakeClock(),
        **options,
    }
    return kopexa.Kopexa(**options)


def test_an_unusable_200_to_a_write_names_its_status():
    with pytest.raises(kopexa.UncertainError) as caught:
        client(FakeKopexa(*[answer(b"<html>")] * 4)).assets.create("1", {"displayName": "x"})
    assert caught.value.status == 200


def test_a_malformed_proxy_in_the_environment_raises_our_error(monkeypatch):
    # requests raises a bare TypeError for a proxy without a host.
    monkeypatch.setenv("https_proxy", "http://user:pass@")
    with pytest.raises(kopexa.ConnectionError):
        app(api_url="https://a.test").spaces.list_page()


# -- a create that may have arrived is only repeated with its key -----------------------------


@pytest.fixture
def tls(tmp_path):
    """A certificate for api.test."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.test")])
    now = datetime.datetime.now(datetime.UTC)
    day = datetime.timedelta(days=1)
    usage = x509.KeyUsage(True, False, False, False, False, True, True, False, False)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - day)
        .not_valid_after(now + day)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("api.test")]), False)
        .add_extension(x509.BasicConstraints(True, None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(usage, True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "ca.pem"
    path.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(path)


class Tunnel:
    """An HTTPS proxy with Kopexa behind it. Kopexa gets each request, then the
    connection ends without an answer."""

    def __init__(self, certificate, end, status=b"200 OK"):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate)
        self.end, self.status, self.keys = end, status, []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.answer, args=(connection,), daemon=True).start()

    def answer(self, connection):
        self.read_head(connection)
        connection.sendall(b"HTTP/1.1 " + self.status + b"\r\nContent-Length: 0\r\n\r\n")
        if not self.status.startswith(b"200"):
            connection.close()
            return
        secure = self.context.wrap_socket(connection, server_side=True)
        self.keys.append(key_in(self.read_head(secure)))
        if self.end == "reset":
            secure.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        secure.close()

    @staticmethod
    def read_head(connection):
        data = b""
        while b"\r\n\r\n" not in data and (more := connection.recv(4096)):
            data += more
        return data


def key_in(head):
    [line] = [x for x in head.split(b"\r\n") if x.startswith(b"Idempotency-Key: ")]
    return line


def signed_in(**options):
    made = app(**options)
    made._transport.auth._token = "kpi_1"
    made._transport.auth._renew_at = float("inf")
    return made


@pytest.mark.parametrize("end", ["close", "reset"])
def test_a_create_lost_behind_a_proxy_is_repeated_with_its_key(tls, end):
    proxy = Tunnel(tls, end)
    c = signed_in(api_url="https://api.test", proxies={"https": proxy.url}, ca_bundle=tls)
    with pytest.raises(kopexa.UncertainError):
        c.issues.create("1", {"displayName": "x"})
    assert len(proxy.keys) == 4
    assert len(set(proxy.keys)) == 1
    proxy.listener.close()


def test_a_proxy_that_refuses_the_tunnel_received_nothing(tls):
    proxy = Tunnel(tls, "close", status=b"502 Bad Gateway")
    c = signed_in(api_url="https://api.test", proxies={"https": proxy.url}, ca_bundle=tls)
    with pytest.raises(kopexa.ConnectionError, match="proxy"):
        c.issues.create("1", {"displayName": "x"})
    proxy.listener.close()


def test_the_callers_own_error_says_nothing_about_ours():
    received = []
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            received.append(key_in(connection.recv(65536)))
            connection.close()

    threading.Thread(target=serve, daemon=True).start()
    c = signed_in(api_url=f"http://127.0.0.1:{listener.getsockname()[1]}")
    try:
        requests.get("http://127.0.0.1:9", timeout=1)
    except requests.ConnectionError:  # "another system is down, so open a ticket"
        with pytest.raises(kopexa.UncertainError):
            c.issues.create("1", {"displayName": "x"})
    assert len(received) == 4
    assert len(set(received)) == 1
    listener.close()


def test_a_lost_update_stays_uncertain_when_the_login_fails_next():
    fake = FakeKopexa(BROKEN)
    c = client(fake)
    c._transport.auth.token(Budget(FakeClock(), 0))
    fake.token_answers = [answer({"error": "invalid_client"}, 401)]
    first = fake.send

    def send(method, url, **kwargs):
        result = first(method, url, **kwargs)
        if method == "PATCH":
            c._transport.auth.invalidate("kpi_1")
        return result

    fake.send = send
    with pytest.raises(kopexa.UncertainError, match="invalid_client"):
        c.assets.update(NAME, {"serial": "x"})


# -- others ---------------------------------------------------------------------


class JobTimeout(Exception):
    """What a job queue raises from a signal to stop a job."""


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="no signals")
def test_a_job_queue_can_stop_a_call():
    def stop(*_):
        raise JobTimeout

    listener = socket.create_server(("127.0.0.1", 0))
    c = signed_in(api_url=f"http://127.0.0.1:{listener.getsockname()[1]}")
    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 0.1)
    try:
        with pytest.raises(JobTimeout):
            c.spaces.list_page()
    finally:
        signal.signal(signal.SIGALRM, before)
        listener.close()


def test_an_empty_ca_bundle_does_not_switch_off_the_check():
    with pytest.raises(kopexa.ConfigurationError, match="ca_bundle"):
        app(ca_bundle="")


@pytest.mark.parametrize(
    ("changes", "hint"),
    [
        ({"criticality": "HIGH"}, "did you mean CRITICALITY_HIGH"),
        ({"status": "ASSET_STATUS_DISPOSD"}, "ASSET_STATUS_DISPOSED"),
        ({"status": 5}, "known are"),
        ({"status": "ASSET_STATUS_UNSPECIFIED"}, "did you mean"),
    ],
)
def test_a_value_kopexa_would_drop_silently(changes, hint):
    fake = FakeKopexa(lambda r: answer({"results": [{}]}))
    with pytest.raises(kopexa.InvalidInputError, match=hint):
        client(fake).assets.update(NAME, changes)
    with pytest.raises(kopexa.InvalidInputError, match=hint):
        record = changes if "status" in changes else {"onCreate": changes}
        list(client(fake).assets.batch_upsert("1", [record]))
    assert fake.calls == []


def test_a_value_newer_than_this_sdk():
    fake = FakeKopexa()
    client(fake).assets.update(NAME, {"status": "ASSET_STATUS_NEW"}, allow_unknown_fields=True)
    assert fake.calls[0].json == {"status": "ASSET_STATUS_NEW"}


def test_limits_leave_all_attempts_for_failures():
    limits = [refusal(429, 8, Retry_After="1")] * 6
    clock = FakeClock()
    client(FakeKopexa(*limits, BROKEN, BROKEN, BROKEN, answer({})), clock).assets.get(NAME)
    assert clock.slept[-3:] == [0.5, 1.0, 2.0]


@pytest.mark.parametrize("token", [["x"], {"a": 1}, 5])
def test_a_page_token_that_is_no_text(token):
    fake = FakeKopexa(answer({"assets": [], "nextPageToken": token}))
    with pytest.raises(kopexa.KopexaError, match="nextPageToken"):
        list(client(fake).assets.list("1"))


def test_a_mask_with_something_else_in_it():
    with pytest.raises(kopexa.InvalidInputError):
        client(FakeKopexa()).assets.update(NAME, {"serial": "x"}, update_mask=[1])


def test_clear_fields_as_a_list():
    fake = FakeKopexa(lambda r: answer({"results": [{}]}))
    c = client(fake)
    list(c.issues.batch_upsert("1", [{"clearFields": ["startDate"], "priority": None}]))
    assert fake.calls[0].json["issues"][0]["clearFields"] == "startDate,priority"
    for wrong in (5, [5]):
        with pytest.raises(kopexa.InvalidInputError):
            list(c.issues.batch_upsert("1", [{"clearFields": wrong}]))


def test_an_ipv6_address_keeps_its_brackets():
    assert app(api_url="https://[::1]:8443")._transport.api_url == "https://[::1]:8443"


def test_a_close_during_a_call_gets_no_new_token():
    fake = FakeKopexa()
    c = client(fake)

    def close(request):
        c.close()
        return refusal(401, 16)

    fake.answers = [close]
    with pytest.raises(kopexa.ConfigurationError, match="closed"):
        c.assets.get(NAME)
    assert fake.tokens == 1
