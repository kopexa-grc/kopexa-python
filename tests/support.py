"""A clock and a Kopexa that exist only in memory."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl

from kopexa import AppKey, Kopexa
from kopexa._clock import Clock
from kopexa._http import Answer, NoAnswer

KEY = AppKey.generate()
API = "https://api.example.test"
NEVER_SENT = NoAnswer("Kopexa cannot be reached", sent=False)
BROKEN = NoAnswer("the connection broke", sent=True)


class FakeClock(Clock):
    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.slept: list[float] = []
        self.chance = 0.5

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now - 1_000_000

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def random(self) -> float:
        return self.chance


class Request:
    def __init__(self, method: str, url: str, headers: Any, params: Any, body: Any) -> None:
        self.method = method
        self.path = url.removeprefix(API)
        self.url = url
        self.headers = dict(headers)
        self.params = params or []
        self.body = body

    @property
    def json(self) -> Any:
        return json.loads(self.body)

    def __repr__(self) -> str:
        return f"{self.method} {self.path}"


def answer(data: Any = None, status: int = 200, **headers: str) -> Answer:
    body = data if isinstance(data, bytes) else json.dumps(data or {}).encode()
    return Answer(status, {k.replace("_", "-"): v for k, v in headers.items()}, body)


def refusal(status: int, code: int, reason: str = "", field: str = "", **headers: str) -> Answer:
    details: list[dict[str, Any]] = []
    if reason:
        details.append({"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason})
    if field:
        details.append({"fieldViolations": [{"field": field, "description": "wrong"}]})
    return answer({"code": code, "message": "no", "details": details}, status, **headers)


class FakeKopexa:
    """Answers API calls from a list or a function; hands out tokens by itself."""

    def __init__(self, *answers: Answer | NoAnswer | Callable[[Request], Any]) -> None:
        self.answers = list(answers)
        self.calls: list[Request] = []
        self.token_calls: list[Request] = []
        self.revoked: list[str] = []
        self.token_answers: list[Answer | NoAnswer] = []
        self.tokens = 0
        self.closed = False

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Any,
        params: Any = None,
        body: Any = None,
        attempt: int = 1,
        timeout: Any = None,
    ) -> Answer | NoAnswer:
        request = Request(method, url, headers, params, body)
        if request.path == "/v1/oauth/token":
            self.token_calls.append(request)
            if self.token_answers:
                return self.token_answers.pop(0)
            self.tokens += 1
            return answer({"access_token": f"kpi_{self.tokens}", "expires_in": 600})
        if request.path == "/v1/oauth/revoke":
            self.revoked.append(body["token"])
            return answer({})
        self.calls.append(request)
        if not self.answers:
            return answer({})
        first = self.answers[0]
        if callable(first):
            return first(request)
        return self.answers.pop(0)

    def close(self) -> None:
        self.closed = True

    def reset_after_fork(self) -> None:
        pass


def client(fake: FakeKopexa, clock: Clock | None = None, **options: Any) -> Kopexa:
    if "token" not in options:
        options = {"app_id": "42", "installation_id": "inst_1", "private_key": KEY, **options}
    made = Kopexa(api_url=API, clock=clock or FakeClock(), **options)
    made._transport._http = fake  # type: ignore[assignment]
    return made


def query(request: Request) -> dict[str, str]:
    return dict(request.params if isinstance(request.params, list) else parse_qsl(request.params))
