import pytest
from hypothesis import given
from hypothesis import strategies as st
from support import BROKEN, FakeClock, FakeKopexa, answer, client, query, refusal

import kopexa
from kopexa import _input
from kopexa._generated.fields import FIELDS

NAME = "spaces/1/assets/2"


# -- names ----------------------------------------------------------------------


@pytest.mark.parametrize("space", ["1", "spaces/1"])
def test_both_ways_to_name_a_space(space):
    fake = FakeKopexa()
    client(fake).assets.list_page(space)
    assert fake.calls[0].path == "/v1/spaces/1/assets"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "2",
        "spaces/1",
        "spaces/1/assets/",
        "spaces/1/assets/../../x",
        "spaces/1/assets/..",
        "spaces/1/assets/2?x=1",
        "spaces/1/assets/2#x",
        "spaces/1/assets/2:archive",
        "spaces/1/assets/%2e",
        "spaces/1/assets/2/",
        "/spaces/1/assets/2",
        "spaces/1/vendors/2",
        "spaces/1/assets/2\n",
        None,
        5,
    ],
)
def test_names_of_something_else(name):
    fake = FakeKopexa()
    for call in (fake_get := client(fake).assets).get, fake_get.delete:
        with pytest.raises(kopexa.InvalidInputError, match="not a name like"):
            call(name)
    assert fake.calls == []


@given(st.text())
def test_no_name_leads_elsewhere(text):
    try:
        path = _input.resource_path(f"spaces/1/assets/{text}", "spaces/*/assets/*")
    except kopexa.InvalidInputError:
        return
    assert path.count("/") == 5
    assert not set(path) & set("?#%:\\ \n")
    assert path.rsplit("/", 1)[1] not in (".", "..")


# -- updates --------------------------------------------------------------------


def update(resource, name, changes, **options):
    fake = FakeKopexa()
    getattr(client(fake), resource).update(name, changes, **options)
    [request] = fake.calls
    assert request.method == "PATCH"
    return query(request)["updateMask"], request.json


def test_the_mask_comes_from_the_changes():
    assert update("assets", NAME, {"serial": "x", "location": None, "fields": {"a": None}}) == (
        "serial,location,fields",
        {"serial": "x", "fields": {"a": None}},
    )
    assert update("vendors", "spaces/1/vendors/2", {"review": {"interval": None}}) == (
        "review.interval",
        {"review": {}},
    )
    mask, body = update("vendors", "spaces/1/vendors/2", {"review": None})
    assert "review.interval" in mask.split(",")
    assert body == {}


def test_a_mask_by_hand():
    assert update("assets", NAME, {"serial": "x"}, update_mask=["serial", "model"]) == (
        "serial,model",
        {"serial": "x"},
    )


@pytest.mark.parametrize(
    ("changes", "options", "says"),
    [
        ({}, {}, "nothing to change"),
        ({"serialNumber": "x"}, {}, "did you mean serial"),
        ({"name": "x"}, {}, "only Kopexa writes name"),
        ({"serial": "x"}, {"update_mask": "serial"}, "list"),
        ({"serial": "x"}, {"update_mask": []}, "nothing"),
        ({}, {}, "nothing"),
        ([], {}, "dictionary"),
        ({5: "x"}, {}, "texts"),
    ],
)
def test_updates_that_would_go_wrong(changes, options, says):
    with pytest.raises(kopexa.InvalidInputError, match=says):
        update("assets", NAME, changes, **options)


def test_a_review_that_is_none():
    for value in ("x", {"unknown": 1}):
        with pytest.raises(kopexa.InvalidInputError):
            update("vendors", "spaces/1/vendors/2", {"review": value})


def test_a_field_newer_than_this_sdk():
    assert update("assets", NAME, {"brandNew": 1}, allow_unknown_fields=True) == (
        "brandNew",
        {"brandNew": 1},
    )


def test_the_caller_keeps_their_record():
    record = {"displayName": "x", "priority": None}
    fake = FakeKopexa(answer({"results": [{}]}))
    [result] = client(fake).issues.batch_upsert("1", [record])
    assert record == {"displayName": "x", "priority": None}
    assert result["record"] is record


# -- creating -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record", "field"),
    [
        ({"displayNam": "x"}, "displayNam"),
        ({"displayName": None}, "displayName"),
        ({"createTime": "x"}, "createTime"),
    ],
)
def test_records_that_would_go_wrong(record, field):
    fake = FakeKopexa()
    with pytest.raises(kopexa.InvalidInputError) as caught:
        client(fake).assets.create("1", record)
    assert caught.value.field == field
    with pytest.raises(kopexa.InvalidInputError):
        client(fake).assets.create("1", [record])
    assert fake.calls == []


def test_a_typing_mistake_deep_inside():
    record = {"displayName": "x", "assignees": [{"id": "1"}, {"emial": "a"}]}
    with pytest.raises(kopexa.InvalidInputError) as caught:
        client(FakeKopexa()).issues.create("1", record)
    assert caught.value.field == "assignees[1].emial"


# -- lists ----------------------------------------------------------------------


def test_pages_are_fetched_while_iterating():
    fake = FakeKopexa(
        answer({"assets": [{"name": "a"}, {"name": "b"}], "nextPageToken": "t1"}),
        answer({"nextPageToken": "t2"}),
        answer({"assets": [{"name": "c"}], "nextPageToken": ""}),
    )
    assets = client(fake).assets.list("1", order_by="x")
    assert fake.calls == []
    assert next(assets)["name"] == "a"
    assert len(fake.calls) == 1
    assert [a["name"] for a in assets] == ["b", "c"]
    assert [query(r) for r in fake.calls] == [
        {"orderBy": "x"},
        {"orderBy": "x", "pageToken": "t1"},
        {"orderBy": "x", "pageToken": "t2"},
    ]


def test_a_page_token_that_leads_nowhere():
    fake = FakeKopexa(lambda r: answer({"assets": [{}], "nextPageToken": "t"}))
    with pytest.raises(kopexa.KopexaError, match="twice"):
        list(client(fake).assets.list("1"))
    assert len(fake.calls) == 2


def test_lists_without_pages():
    fake = FakeKopexa(lambda r: answer({r.path.rsplit("/", 1)[1]: [{"name": "x"}]}))
    c = client(fake)
    assert c.asset_kinds.list("1") == [{"name": "x"}]
    assert c.issue_states.list("1") == [{"name": "x"}]


@pytest.mark.parametrize("items", ["x", [1], {"a": 1}])
def test_an_answer_with_something_else_in_it(items):
    with pytest.raises(kopexa.KopexaError, match="usable"):
        list(client(FakeKopexa(answer({"assets": items}))).assets.list("1"))


# -- batches --------------------------------------------------------------------


def records(count):
    return [{"displayName": f"a{i}"} for i in range(count)]


def echo(request):
    items = request.json["assets"]
    return answer(
        {"results": [{"outcome": "UPSERT_OUTCOME_CREATED", "asset": item} for item in items]}
    )


@pytest.mark.parametrize(
    ("count", "calls"), [(0, []), (1, [1]), (200, [200]), (201, [200, 1]), (1000, [200] * 5)]
)
def test_batches_of_200_in_order(count, calls):
    fake = FakeKopexa(echo)
    given_records = records(count)
    results = list(client(fake).assets.batch_upsert("1", iter(given_records)))
    assert [len(r.json["assets"]) for r in fake.calls] == calls
    assert [r["record"] for r in results] == given_records
    assert all(r["record"] == r["asset"] and r["repeated"] is False for r in results)


def test_a_batch_reads_no_further_than_it_sends():
    fake, taken = FakeKopexa(echo), []
    source = (taken.append(r) or r for r in records(1000))
    results = client(fake).assets.batch_upsert("1", source)
    assert (taken, fake.calls) == ([], [])
    next(results)
    assert (len(taken), len(fake.calls)) == (200, 1)


def described(*sizes):
    return [
        {"displayName": f"a{i}", "onCreate": {"description": "x" * n}} for i, n in enumerate(sizes)
    ]


@pytest.mark.parametrize(
    ("sizes", "calls"),
    [
        ([1_000_000] * 7, [3, 3, 1]),
        ([20_000] * 200, [199, 1]),
        ([5_000_000, 1, 1], [1, 2]),
        ([1, 5_000_000, 1], [1, 1, 1]),
        ([3_999_900, 1], [1, 1]),
        ([1_000_000, *[1] * 200], [200, 1]),
    ],
)
def test_long_texts_make_smaller_calls(sizes, calls):
    fake, given = FakeKopexa(echo), described(*sizes)
    results = list(client(fake).assets.batch_upsert("1", iter(given)))
    assert [len(r.json["assets"]) for r in fake.calls] == calls
    assert [r["record"] for r in results] == [r["asset"] for r in results] == given
    assert all(len(r.body) < 4 << 20 for r in fake.calls if len(r.json["assets"]) > 1)


def test_the_size_counts_as_sent():
    fake = FakeKopexa(echo)
    given = [{"displayName": "ü", "onCreate": {"description": "ü€😀" * 100_000}} for _ in range(9)]
    assert [r["asset"] for r in client(fake).assets.batch_upsert("1", given)] == given
    assert [len(r.json["assets"]) for r in fake.calls] == [4, 4, 1]
    assert "ü€😀".encode() in fake.calls[0].body


def test_a_bad_record_after_a_full_call():
    fake = FakeKopexa(echo)
    bad = [*described(*[1_000_000] * 4), {"displayName": "x", "seriall": 1}]
    with pytest.raises(kopexa.InvalidInputError) as caught:
        list(client(fake).assets.batch_upsert("1", bad))
    assert (caught.value.field, caught.value.confirmed) == ("records[4].seriall", 3)


def test_a_batch_after_an_uncertain_end():
    fake = FakeKopexa(BROKEN, answer({"results": [{"outcome": "UPSERT_OUTCOME_UNCHANGED"}]}), echo)
    results = list(client(fake).assets.batch_upsert("1", records(1)))
    assert results[0]["repeated"] is True


def test_what_was_done_before_a_failure():
    fake = FakeKopexa()
    fake.answers = [
        lambda r: echo(r) if len(fake.calls) < 3 else refusal(403, 7),
    ]
    results = client(fake).assets.batch_upsert("1", records(500))
    done = []
    with pytest.raises(kopexa.PermissionDeniedError) as caught:
        for result in results:
            done.append(result)
    assert len(done) == caught.value.confirmed == 400


def test_a_bad_record_is_named_by_its_place():
    fake = FakeKopexa(echo)
    bad = [*records(250), {"displayName": "x", "seriall": 1}]
    with pytest.raises(kopexa.InvalidInputError) as caught:
        list(client(fake).assets.batch_upsert("1", bad))
    assert caught.value.field == "records[250].seriall"
    assert caught.value.confirmed == 200
    with pytest.raises(kopexa.InvalidInputError, match=r"records\[0\]"):
        list(client(fake).assets.batch_upsert("1", ["x"]))


@pytest.mark.parametrize("results", [[], [{}, {}, {}], None])
def test_results_that_do_not_fit(results):
    fake = FakeKopexa(answer({"results": results}))
    with pytest.raises(kopexa.UncertainError, match="results for 2 records"):
        list(client(fake).assets.batch_upsert("1", records(2)))


def test_none_in_a_batch():
    fake = FakeKopexa(lambda r: answer({"results": [{}]}))
    c = client(fake)
    with pytest.raises(kopexa.InvalidInputError, match="None"):
        list(c.assets.batch_upsert("1", [{"displayName": "x", "serial": None}]))
    list(c.assets.batch_upsert("1", [{"displayName": "x", "fields": {"a": None}}]))
    assert fake.calls[0].json["assets"][0]["fields"] == {"a": None}
    list(
        c.issues.batch_upsert(
            "1", [{"displayName": "x", "clearFields": "startDate", "priority": None}]
        )
    )
    assert fake.calls[1].json["issues"] == [
        {"displayName": "x", "clearFields": "startDate,priority"}
    ]


def test_kopexa_names_the_source_itself():
    fake = FakeKopexa(echo)
    list(client(fake).assets.batch_upsert("1", records(1)))
    assert set(fake.calls[0].json) == {"assets"}


@pytest.mark.parametrize("wrong", [{"displayName": "x"}, "x", b"x", None, 5])
def test_one_record_is_no_list(wrong):
    with pytest.raises(kopexa.InvalidInputError, match="list"):
        client(FakeKopexa()).assets.batch_upsert("1", wrong)


def test_an_error_of_the_callers_own_comes_through():
    def broken():
        yield {"displayName": "x"}
        raise KeyError("mine")

    with pytest.raises(KeyError, match="mine"):
        list(client(FakeKopexa(echo)).assets.batch_upsert("1", broken()))


value = st.none() | st.booleans() | st.integers() | st.text() | st.lists(st.integers())
key = st.sampled_from([*FIELDS["UpsertIssue"], *FIELDS["UpsertAsset"]]) | st.text() | st.integers()


@given(st.dictionaries(key, value), st.booleans())
def test_any_record_is_sent_or_refused(record, unknown):
    fake = FakeKopexa(lambda r: answer({"results": [{}]}))
    c = client(fake, FakeClock())
    for call in (
        lambda: list(c.assets.batch_upsert("1", [record], allow_unknown_fields=unknown)),
        lambda: list(c.issues.batch_upsert("1", [record], allow_unknown_fields=unknown)),
        lambda: c.assets.update(NAME, record, allow_unknown_fields=unknown),
        lambda: c.vendors.update("spaces/1/vendors/1", record, allow_unknown_fields=unknown),
    ):
        try:
            call()
        except kopexa.InvalidInputError:
            pass


def test_an_etag_goes_along_but_is_no_change():
    kind = "spaces/1/assetKinds/X_RACK"
    assert update("asset_kinds", kind, {"etag": "5b1f0c", "fields": []}) == (
        "fields",
        {"etag": "5b1f0c", "fields": []},
    )
    with pytest.raises(kopexa.InvalidInputError, match="nothing"):
        update("asset_kinds", kind, {"etag": "5b1f0c"})
