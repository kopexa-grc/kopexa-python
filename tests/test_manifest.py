import base64
import json
from urllib.parse import urlsplit

import pytest
from support import KEY

import kopexa
from kopexa import AppManifest


def manifest(**changes):
    return AppManifest(
        **{
            "name": "NetBox",
            "permissions": {"assets": "write"},
            "key": KEY,
            "redirect_url": "https://netbox.example.com/plugins/kopexa/connected/",
            **changes,
        }
    )


def decode(link):
    fragment = dict(p.split("=", 1) for p in urlsplit(link).fragment.split("&"))
    raw = fragment["manifest"]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))), fragment["state"]


def test_the_link():
    link = manifest(
        description="Bringt Geräte nach Kopexa",
        homepage_url="https://example.com",
        logo_url="https://example.com/logo.png",
        setup_url="https://netbox.example.com/installed",
        webhook_url="https://netbox.example.com/hook",
        events=["com.kopexa.asset.updated"],
    ).link("a&b=c")
    parts = urlsplit(link)
    assert (parts.scheme, parts.netloc, parts.path, parts.query) == (
        "https",
        "app.kopexa.com",
        "/apps/new",
        "",
    )
    data, state = decode(link)
    assert state == "a%26b%3Dc"
    assert data == {
        "version": 1,
        "name": "NetBox",
        "description": "Bringt Geräte nach Kopexa",
        "homepage_url": "https://example.com",
        "logo_url": "https://example.com/logo.png",
        "setup_url": "https://netbox.example.com/installed",
        "redirect_url": "https://netbox.example.com/plugins/kopexa/connected/",
        "permissions": {"assets": "write"},
        "events": ["com.kopexa.asset.updated"],
        "webhook": {"url": "https://netbox.example.com/hook", "active": True},
        "public_key": KEY.public_jwk,
    }


def test_the_private_key_stays_here():
    data, _ = decode(manifest().link("s"))
    assert set(data["public_key"]) == {"kty", "crv", "x"}
    private = KEY.private_pem.splitlines()[1]
    assert private not in json.dumps(data)
    assert private not in repr(manifest())


def test_only_what_is_set():
    data, _ = decode(manifest(redirect_url="").link("s"))
    assert set(data) == {"version", "name", "permissions", "public_key"}


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": ""}, "name"),
        ({"name": "x" * 35}, "name"),
        ({"permissions": {"assets": "admin"}}, "permissions"),
        ({"redirect_url": "http://netbox.internal/x"}, "redirect_url"),
        ({"redirect_url": "javascript:alert(1)"}, "redirect_url"),
        ({"setup_url": "/relative"}, "setup_url"),
        ({"homepage_url": "http://[broken"}, "homepage_url"),
        ({"webhook_url": "http://hook.example.com"}, "webhook_url"),
        ({"webhook_url": "https://u:p@hook.example.com"}, "webhook_url"),
        ({"webhook_url": "https://localhost/hook"}, "webhook_url"),
        ({"webhook_url": "https://hook.example.com:x/"}, "webhook_url"),
        ({"logo_url": "http://example.com/logo.png"}, "logo_url"),
        ({"logo_url": "https://u:p@example.com/logo.png"}, "logo_url"),
        ({"logo_url": "https://127.0.0.1/logo.png"}, "logo_url"),
        ({"logo_url": "https://example.com:8443/logo.png"}, "logo_url"),
        ({"logo_url": "logo.png"}, "logo_url"),
    ],
)
def test_refused_before_anybody_sees_it(changes, field):
    with pytest.raises(kopexa.InvalidInputError) as caught:
        manifest(**changes).link("s")
    assert caught.value.field == field


@pytest.mark.parametrize("url", ["http://localhost:8000/x", "http://127.0.0.1/x"])
def test_this_machine_may_use_http(url):
    manifest(redirect_url=url).link("s")


def test_too_long():
    with pytest.raises(kopexa.InvalidInputError, match="longer"):
        manifest(description="x" * 16_000).link("s")
    for state in ("", "x" * 501, "\ud800", None, 5):
        with pytest.raises(kopexa.InvalidInputError):
            manifest().link(state)


def test_the_return():
    state = kopexa.new_state()
    assert len(state) >= 40
    assert state != kopexa.new_state()
    assert kopexa.read_registration(f"?app_id=42&state={state}", state=state) == "42"
    assert kopexa.read_registration({"app_id": "42", "state": state}, state=state) == "42"


@pytest.mark.parametrize(
    "query",
    [
        "app_id=42",
        "app_id=42&state=other",
        "app_id=42&state=",
        "app_id=&state=s",
        "app_id=x&state=s",
        "app_id=42&app_id=43&state=s",
        "app_id=42&state=s&state=s",
        "app_id=٣&state=s",
        "&".join(["a=1"] * 60) + "&app_id=42&state=s",
        {"app_id": 42, "state": "s"},
        {"app_id": "42", "state": "\ud800"},
    ],
)
def test_a_return_that_is_not_ours(query):
    with pytest.raises(kopexa.InvalidInputError):
        kopexa.read_registration(query, state="s")


def test_an_empty_state_never_matches():
    for state in ("", None, 5):
        with pytest.raises(kopexa.InvalidInputError):
            kopexa.read_registration("app_id=42&state=", state=state)


def test_installing():
    assert kopexa.install_link("42") == "https://app.kopexa.com/apps/42/install"
    assert kopexa.install_link("42", app_url="http://localhost:3000/") == (
        "http://localhost:3000/apps/42/install"
    )
    assert kopexa.read_installation("installation_id=abc_1&setup_action=install") == "abc_1"
    for query in (
        "",
        "installation_id=",
        "installation_id=a/b",
        "installation_id=a&installation_id=b",
    ):
        with pytest.raises(kopexa.InvalidInputError):
            kopexa.read_installation(query)
    for app_id, app_url in (
        ("4/2", kopexa.manifest.APP_URL),
        (5, kopexa.manifest.APP_URL),
        ("42", "http://evil.test"),
        ("42", ""),
    ):
        with pytest.raises(kopexa.InvalidInputError):
            kopexa.install_link(app_id, app_url=app_url)
