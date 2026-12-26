"""Over real sockets: connections, time limits, proxies, threads and processes."""

from __future__ import annotations

import json
import logging
import multiprocessing
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from support import KEY, FakeClock

import kopexa


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.connections = 0
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.tokens = 0
        self.valid: set[str] = set()
        self.behave = None
        self.url = f"http://127.0.0.1:{self.server_port}"

    def paths(self, path):
        return [s for s in self.seen if s[1].startswith(path)]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def setup(self):
        super().setup()
        with self.server.lock:
            self.server.connections += 1

    def log_message(self, *args):
        pass

    def reply(self, data, status=200, **headers):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        server = self.server
        asked = self.path
        self.path = asked.removeprefix(server.url)  # a proxy is asked for the whole address
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with server.lock:
            server.seen.append((self.command, asked, dict(self.headers)))
        if self.path == "/v1/oauth/token":
            with server.lock:
                server.tokens += 1
                token = f"kpi_{server.tokens}"
                server.valid.add(token)
            return self.reply({"access_token": token, "expires_in": 600})
        if self.path == "/v1/oauth/revoke":
            return self.reply({})
        if server.behave and server.behave(self, body):
            return None
        if self.headers["Authorization"].removeprefix("DPoP ") not in server.valid:
            return self.reply({"code": 16, "message": "token"}, 401)
        if self.path.endswith(":batchUpsert"):
            return self.reply(
                {
                    "results": [
                        {"outcome": "UPSERT_OUTCOME_CREATED"} for _ in json.loads(body)["assets"]
                    ]
                }
            )
        return self.reply({"spaces": [{"name": "spaces/1"}]})

    do_GET = do_POST = do_PATCH = do_DELETE = handle_any


@pytest.fixture
def server(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    made = Server()
    thread = threading.Thread(target=made.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield made
    made.shutdown()
    made.server_close()


def connect(server, **options):
    options = {
        "app_id": "42",
        "installation_id": "i",
        "private_key": KEY,
        "clock": FakeClock(),
        **options,
    }
    return kopexa.Kopexa(api_url=server.url, **options)


def test_ten_thousand_records_over_one_connection(server):
    with connect(server) as c:
        records = ({"displayName": f"a{i}"} for i in range(10_000))
        assert sum(1 for _ in c.assets.batch_upsert("1", records)) == 10_000
        assert len(server.paths("/v1/spaces/1/assets:batchUpsert")) == 50
        assert server.tokens == 1
        assert server.connections == 1
    assert len(server.paths("/v1/oauth/revoke")) == 1


def test_what_is_sent(server):
    with connect(server) as c:
        list(c.spaces.list(page_size=3))
    [(method, path, headers)] = server.paths("/v1/spaces")
    assert (method, path) == ("GET", "/v1/spaces?pageSize=3")
    assert headers["User-Agent"] == f"kopexa-python/{kopexa.__version__}"
    assert headers["Accept"] == "application/json"


def test_netrc_does_not_replace_our_login(server, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login someone password else\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    with connect(server) as c:
        c.spaces.list_page()
    for _, path, headers in server.seen:
        assert not headers.get("Authorization", "").startswith("Basic"), path


def test_the_callers_proxy_beats_the_environment(server, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    with pytest.raises(kopexa.ConnectionError, match="proxy"):
        connect(server).spaces.list_page()
    for key in ("http", "all"):
        with connect(server, proxies={key: server.url}) as c:
            c.spaces.list_page()
    assert server.seen[0][1].startswith("http://127.0.0.1")  # asked as a proxy


def test_a_proxys_password_stays_out(server, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(kopexa.ConnectionError) as caught:
        connect(server, proxies={"http": "http://user:hunter2@127.0.0.1:9"}).spaces.list_page()
    assert "hunter2" not in str(caught.value) + caplog.text
    assert caught.value.__context__ is None
    for proxy in ("http://user:hunter2@", "nonsense://user:hunter2@x", "http://[hunter2"):
        with pytest.raises(kopexa.ConfigurationError) as refused:
            connect(server, proxies={"http": proxy})
        assert "hunter2" not in str(refused.value)
        monkeypatch.setenv("http_proxy", proxy)
        with pytest.raises(kopexa.ConnectionError) as caught:
            connect(server).spaces.list_page()
        assert "hunter2" not in str(caught.value) + caplog.text


def test_nothing_secret_in_the_log(server, caplog):
    caplog.set_level(logging.DEBUG)
    with connect(server) as c:
        c.spaces.list_page()
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "kopexa")
    assert "GET http://127.0.0.1" in text
    assert "kpi_" not in caplog.text
    assert "eyJ" not in caplog.text


def cut(handler, body):
    handler.connection.shutdown(socket.SHUT_RDWR)
    handler.close_connection = True
    return True


def test_a_cut_connection(server):
    def once(handler, body):
        server.behave = None
        return cut(handler, body)

    server.behave = once
    with connect(server) as c:
        assert len(list(c.spaces.list())) == 1
        server.behave = cut
        with pytest.raises(kopexa.UncertainError):
            c.assets.create("1", {"displayName": "x"})
        sent = server.paths("/v1/spaces/1/assets")
        assert len(sent) == 4
        assert len({call[2]["Idempotency-Key"] for call in sent}) == 1


def test_an_answer_cut_short(server):
    def short(handler, body):
        handler.send_response(200)
        handler.send_header("Content-Length", "1000")
        handler.end_headers()
        handler.wfile.write(b'{"name"')
        handler.wfile.flush()
        return cut(handler, body)

    server.behave = short
    with connect(server) as c, pytest.raises(kopexa.UncertainError):
        c.assets.create("1", {"displayName": "x"})


def test_a_wrong_encoding(server):
    server.behave = lambda h, b: h.reply(b"not gzip", Content_Encoding="gzip") or True
    with connect(server) as c, pytest.raises(kopexa.ConnectionError):
        c.spaces.list_page()


def test_a_slow_answer(server):
    server.behave = lambda h, b: time.sleep(0.4) or cut(h, b)
    with connect(server, timeout=(1, 0.05), max_attempts=2) as c:
        with pytest.raises(kopexa.ConnectionError, match="in time"):
            c.spaces.list_page()
        with pytest.raises(kopexa.UncertainError, match="in time"):
            c.assets.create("1", {"displayName": "x"})


def test_nobody_there():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}"
    c = kopexa.Kopexa(
        app_id="1", installation_id="i", private_key=KEY, api_url=url, clock=FakeClock()
    )
    with pytest.raises(kopexa.ConnectionError, match=r"cannot be reached$"):
        c.assets.create("1", {"displayName": "x"})


def test_a_missing_ca_file(tmp_path):
    c = kopexa.Kopexa(
        app_id="1",
        installation_id="i",
        private_key=KEY,
        api_url="https://127.0.0.1:9",
        ca_bundle=str(tmp_path / "no"),
        clock=FakeClock(),
    )
    with pytest.raises(kopexa.ConnectionError, match="ca_bundle"):
        c.spaces.list_page()


def test_a_redirect_is_not_followed(server):
    server.behave = lambda h, b: h.reply({}, 302, Location=server.url + "/stolen") or True
    with connect(server) as c, pytest.raises(kopexa.APIError) as caught:
        c.spaces.list_page()
    assert caught.value.status == 302
    assert server.paths("/stolen") == []


def test_cookies_are_not_kept(server):
    server.behave = lambda h, b: h.reply({}, Set_Cookie="a=b") or True
    with connect(server) as c:
        c.spaces.list_page()
        c.spaces.list_page()
    assert all("Cookie" not in headers for _, _, headers in server.seen)


def test_twenty_threads_and_an_expired_token(server):
    with connect(server) as c:
        c.spaces.list_page()
        server.valid.clear()
        results = []

        def work():
            results.append(c.spaces.list_page())

        threads = [threading.Thread(target=work) for _ in range(20)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        assert len(results) == 20
        assert server.tokens <= 3  # one, plus the odd thread that started late


def _in_child(client, pipe):
    client.spaces.list_page()
    pipe.send(client._transport.auth._dpop.key_id)


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="no fork")
@pytest.mark.filterwarnings("ignore:.*multi-threaded.*fork:DeprecationWarning")
def test_a_forked_process_starts_afresh(server):
    with connect(server) as c:
        c.spaces.list_page()
        context = multiprocessing.get_context("fork")
        here, there = context.Pipe()
        with c._transport.auth._lock:  # as if another thread were signing in
            child = context.Process(target=_in_child, args=(c, there))
            child.start()
        child.join(10)
        assert child.exitcode == 0
        assert here.recv() != c._transport.auth._dpop.key_id
        assert server.tokens == 2
        c.spaces.list_page()
        assert server.tokens == 2
        assert server.connections == 2
