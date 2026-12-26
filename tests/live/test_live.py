"""Against a real Kopexa. Writes to the space, so use one made for tests.

    KOPEXA_API_URL=... KOPEXA_APP_ID=... KOPEXA_INSTALLATION_ID=... \\
    KOPEXA_PRIVATE_KEY_FILE=... KOPEXA_SPACE=... [KOPEXA_CA_BUNDLE=...] \\
    uv run pytest -m live tests/live
"""

import os
import uuid
from pathlib import Path

import pytest

import kopexa

pytestmark = pytest.mark.live
RUN = uuid.uuid4().hex[:8]
SPACE = os.environ.get("KOPEXA_SPACE", "")


@pytest.fixture(scope="module")
def client():
    with kopexa.Kopexa(
        app_id=os.environ["KOPEXA_APP_ID"],
        installation_id=os.environ["KOPEXA_INSTALLATION_ID"],
        private_key=Path(os.environ["KOPEXA_PRIVATE_KEY_FILE"]).read_text(),
        api_url=os.environ["KOPEXA_API_URL"],
        ca_bundle=os.environ.get("KOPEXA_CA_BUNDLE"),
    ) as made:
        yield made


def records(**more):
    return [
        {
            "displayName": f"sdk-{RUN}-{i:03}",
            "kind": "HARDWARE",
            "externalType": "sdk-test",
            "externalId": f"{RUN}-{i}",
            "serial": f"{RUN}-{i}",
            **more,
        }
        for i in range(450)
    ]


def test_login_and_spaces(client):
    names = [space["name"] for space in client.spaces.list(page_size=1)]
    assert f"spaces/{SPACE.removeprefix('spaces/')}" in names


def test_assets_from_first_sync_to_disposal(client):
    created = list(client.assets.batch_upsert(SPACE, records()))
    assert {r["outcome"] for r in created} == {"UPSERT_OUTCOME_CREATED"}, created[0]
    again = list(client.assets.batch_upsert(SPACE, records()))
    assert {r["outcome"] for r in again} == {"UPSERT_OUTCOME_UNCHANGED"}
    listed = {
        a["name"]
        for a in client.assets.list(SPACE, external_type="sdk-test", page_size=100)
        if a["externalKey"]["id"].startswith(RUN)
    }
    assert listed == {r["asset"]["name"] for r in created}
    name = min(listed)
    assert client.assets.update(name, {"model": "X1"})["model"] == "X1"
    assert not client.assets.update(name, {"model": None}).get("model")
    disposed = list(client.assets.batch_upsert(SPACE, records(status="ASSET_STATUS_DISPOSED")))
    assert {r["outcome"] for r in disposed} == {"UPSERT_OUTCOME_UPDATED"}
    for asset in listed:  # leave nothing behind, and meet the rate limit on the way
        client.assets.delete(asset)


def test_a_rejected_record_is_a_result(client):
    bad = {**records()[0], "kind": "NO_SUCH_KIND", "externalId": f"{RUN}-bad"}
    [result] = client.assets.batch_upsert(SPACE, [bad])
    assert result["outcome"] == "UPSERT_OUTCOME_REJECTED"
    assert result["rejection"]


def test_one_asset(client):
    asset = client.assets.create(
        SPACE,
        {
            "displayName": f"sdk-{RUN}-one",
            "kind": "HARDWARE",
            "externalKey": {"type": "sdk-test", "id": f"{RUN}-one"},
        },
    )
    assert client.assets.get(asset["name"])["displayName"] == f"sdk-{RUN}-one"
    client.assets.delete(asset["name"])
    with pytest.raises(kopexa.NotFoundError):
        client.assets.get(asset["name"])


def test_refusals(client):
    with pytest.raises(kopexa.InvalidRequestError):
        client.assets.list_page(SPACE, filter="this is no filter (")
    with pytest.raises(kopexa.APIError) as caught:
        client.assets.list_page("999999999999")
    assert caught.value.status in (403, 404)
