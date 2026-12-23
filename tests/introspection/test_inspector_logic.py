"""Unit tests for inspector pure logic and payload parsing unreachable on a
local replica set (index key normalization, collection kind classification,
selection filtering, EJSON serialization, URI scrubbing, Atlas search index
definitions, and sharded/Atlas topology detection)."""

import pytest
from bson import Binary
from pymongo.errors import OperationFailure

from beanie._rights_patterns import Name, Prefix
from beanie.platform.introspection import _inspector as inspector
from beanie.platform.introspection._select import select_collection_names

pytestmark = pytest.mark.unit


# --------------------------------------------------------- pure helper logic


def test_index_keys_normalize_directions_and_geo_keys():
    assert inspector._index_keys({"key": {"_id": 1}}) == (("_id", 1),)
    assert inspector._index_keys({"key": {"n": 1, "s": -1.0}}) == (
        ("n", 1),
        ("s", -1),
    )
    assert inspector._index_keys({"key": {"loc": "2dsphere"}}) == (
        ("loc", "2dsphere"),
    )


def test_a_text_index_lists_each_weighted_field_once():
    raw = {
        "name": "text_idx",
        "key": {"_fts": "text", "_ftsx": 1},
        "weights": {"title": 1, "body": 2},
    }
    assert inspector._index_keys(raw) == (("body", "text"), ("title", "text"))
    rewritten = inspector._with_text_key(raw)
    assert rewritten["key"] == {"title": "text", "body": "text"}


def test_collection_kind_classification():
    assert inspector._kind(None) == "collection"
    assert inspector._kind({"type": "collection"}) == "collection"
    assert inspector._kind({"type": "view"}) == "view"
    assert inspector._kind({"type": "timeseries"}) == "timeseries"
    assert inspector._kind({"options": {"capped": True}}) == "capped"


def test_selected_excludes_system_and_applies_only_and_exclude_globs():
    names = [
        "system.views",
        "orders",
        "order_items",
        "customers",
        "audit_log",
    ]
    assert select_collection_names(names, None, ()) == [
        "audit_log",
        "customers",
        "order_items",
        "orders",
    ]
    assert select_collection_names(names, [Prefix("system")], ()) == []
    assert select_collection_names(
        names, [Prefix("order"), Name("audit_log")], [Name("order_items")]
    ) == [
        "audit_log",
        "orders",
    ]


def test_a_binary_index_option_is_written_as_json_text():
    assert (
        inspector._to_json({"x": Binary(b"ab")})
        == '{"x":{"$binary":{"base64":"YWI=","subType":"00"}}}'
    )


def test_scrub_redacts_connection_strings():
    plain_scheme = "://".join(("mongodb", ""))
    srv_scheme = "://".join(("mongodb+srv", ""))
    text = (
        f"failed at {plain_scheme}user:pass@db.example/app and {srv_scheme}h/d"
    )
    scrubbed = inspector.scrub(text)
    assert plain_scheme not in scrubbed
    assert srv_scheme not in scrubbed
    assert scrubbed.count("<redacted-uri>") == 2


# ------------------- server payloads unreachable on a local replica set


class AsyncItems:
    def __init__(self, items):
        self._items = list(items)

    def __aiter__(self):
        return self._each()

    async def _each(self):
        for item in self._items:
            yield item


class SearchIndexPayloadSource:
    def __init__(self, definitions):
        self._definitions = definitions

    async def list_search_indexes(self):
        return AsyncItems(self._definitions)


class TopologyPayloadSource:
    def __init__(self, commands):
        self._commands = commands

    async def command(self, name):
        return self._commands.get(name, {})


async def test_search_indexes_are_read_with_their_definition():
    source = SearchIndexPayloadSource(
        [
            {
                "name": "vector_idx",
                "type": "vectorSearch",
                "latestDefinition": {"fields": []},
            },
            {"definition": {"mappings": {"dynamic": True}}},
        ]
    )
    specs = await inspector._read_search_indexes(source)
    assert [(s.name, s.type) for s in specs] == [
        ("vector_idx", "vectorSearch"),
        ("", "search"),
    ]
    assert specs[0].definition == '{"fields":[]}'
    assert specs[1].definition == '{"mappings":{"dynamic":true}}'


async def test_a_sharded_server_is_told_by_its_hello():
    source = TopologyPayloadSource(
        {
            "buildInfo": {"version": "8.0.1"},
            "hello": {"msg": "isdbgrid"},
        }
    )
    info = await inspector._server_info(source)
    assert (info.version, info.topology, info.is_atlas) == (
        "8.0.1",
        "sharded",
        False,
    )


async def test_a_replica_set_and_an_atlas_host_are_recognised():
    source = TopologyPayloadSource(
        {
            "buildInfo": {"version": "7.0"},
            "hello": {
                "setName": "rs0",
                "me": "shard-00-00.abc.mongodb.net",
                "hosts": ["shard-00-01.abc.mongodb.net"],
            },
        }
    )
    info = await inspector._server_info(source)
    assert (info.topology, info.is_atlas) == ("replset", True)


class FailingSearchIndexSource:
    def __init__(self, error: Exception):
        self._error = error

    async def list_search_indexes(self):
        raise self._error


async def test_search_indexes_permission_denied_adds_note_and_unexpected_error_raises():
    unauth = FailingSearchIndexSource(
        OperationFailure("not authorized", code=13)
    )
    # 1-arg call remains supported for callers that do not pass notes
    assert await inspector._read_search_indexes(unauth) == ()

    unauth_notes: list[str] = []
    assert await inspector._read_search_indexes(unauth, unauth_notes) == ()
    assert any(
        "search" in note.lower() and "may not" in note.lower()
        for note in unauth_notes
    )

    feature_notes: list[str] = []
    unsupported = FailingSearchIndexSource(
        OperationFailure("SearchNotEnabled", code=31082)
    )
    assert (
        await inspector._read_search_indexes(unsupported, feature_notes) == ()
    )
    assert any(
        "search" in note.lower()
        and (
            "not supported" in note.lower() or "not available" in note.lower()
        )
        for note in feature_notes
    )
    assert unauth_notes != feature_notes

    ns_notes: list[str] = []
    missing = FailingSearchIndexSource(
        OperationFailure("ns not found", code=26)
    )
    assert await inspector._read_search_indexes(missing, ns_notes) == ()
    assert ns_notes == []

    unexpected = FailingSearchIndexSource(
        OperationFailure("internal error", code=8000)
    )
    with pytest.raises(OperationFailure) as caught:
        await inspector._read_search_indexes(unexpected, [])
    assert caught.value.code == 8000


class BuggyDatabaseSource:
    name = "buggy_db"

    async def list_collection_names(
        self, *, authorizedCollections: bool = True
    ):
        return ["orders"]

    async def list_collections(self, **_kwargs):
        raise RuntimeError("unexpected programming bug")

    async def command(self, _name: str):
        return {}


async def test_inspect_database_does_not_swallow_programming_bugs():
    with pytest.raises(RuntimeError, match="unexpected programming bug"):
        await inspector.inspect_database(BuggyDatabaseSource())


def test_from_validator_handles_disabled_non_json_schema_and_invalid_schema():
    from beanie.platform.introspection._infer import InferConfig

    notes_disabled: list[str] = []
    assert (
        inspector._from_validator(
            {"status": {"$exists": True}},
            config=InferConfig(),
            use_validator=False,
            notes=notes_disabled,
        )
        is None
    )
    assert notes_disabled == []

    notes_invalid: list[str] = []
    assert (
        inspector._from_validator(
            {"$jsonSchema": {"bsonType": "string"}},
            config=InferConfig(),
            use_validator=True,
            notes=notes_invalid,
        )
        is None
    )
    assert any("validator could not be used" in n for n in notes_invalid)


class IndexPayloadSource:
    def __init__(self, payloads):
        self._payloads = payloads

    async def list_indexes(self):
        return AsyncItems(self._payloads)


async def test_malformed_index_payload_raises_introspection_error():
    from beanie.exceptions import IntrospectionError

    with pytest.raises(IntrospectionError, match="key") as caught:
        inspector._with_text_key({"name": "broken"})
    assert "index" in caught.value.beanie_hint.lower()

    with pytest.raises(IntrospectionError, match="key") as caught:
        inspector._index_keys({"name": "broken"})
    assert "index" in caught.value.beanie_hint.lower()

    with pytest.raises(IntrospectionError, match="key") as caught:
        inspector._index_keys({"name": "broken", "key": "not-a-mapping"})
    assert "index" in caught.value.beanie_hint.lower()

    for payload, match in (
        ("not-a-mapping", "mapping"),
        ({"key": {"title": 1}}, "name"),
        ({"name": 123, "key": {"title": 1}}, "name"),
        ({"name": "missing_key"}, "key"),
        ({"name": "bad_key", "key": ["title"]}, "key"),
    ):
        with pytest.raises(IntrospectionError, match=match) as caught:
            await inspector._read_indexes(IndexPayloadSource([payload]), [])
        assert "index" in caught.value.beanie_hint.lower()
