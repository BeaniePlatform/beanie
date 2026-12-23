"""A value that is not JSON (such as a datetime, ObjectId, set, bytes, or a
non-text mapping key) is refused when the query is saved, with the path of the
value and a hint, so `dumps` never meets it."""

import datetime as dt
import json

import pytest
from bson import ObjectId

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit


def query_with(value):
    return {
        "collection": "orders",
        "pipeline": [{"$match": {"created_at": {"$gt": value}}}],
    }


@pytest.mark.parametrize(
    "value",
    [dt.datetime(2026, 1, 1), ObjectId(), {1, 2}, b"raw"],
    ids=["datetime", "object id", "set", "bytes"],
)
def test_a_value_that_is_not_json_is_refused_with_its_path(value):
    store = QueryStore()
    with pytest.raises(
        MalformedQueryError, match="only JSON values"
    ) as caught:
        store.save("recent", query_with(value))
    assert caught.value.path == "pipeline[0].$match.created_at.$gt"
    assert "text" in str(caught.value.beanie_hint)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_asave_refuses_it_before_the_backing_is_asked():
    asked = []

    class RecordingBacking:
        async def load(self):
            return []

        async def save(self, name, item):
            asked.append(name)
            return name

        async def delete(self, ref):
            pass

    store = QueryStore(backing=RecordingBacking())
    with pytest.raises(
        MalformedQueryError, match="only JSON values"
    ) as caught:
        await store.asave(
            "recent", query_with(dt.datetime(2026, 1, 1)), on=ALL_COLLECTIONS
        )
    assert caught.value.path == "pipeline[0].$match.created_at.$gt"
    assert "text" in str(caught.value.beanie_hint)
    assert "could not be saved" not in str(caught.value)
    assert asked == []


def test_dumps_never_meets_a_value_that_is_not_json():
    store = QueryStore()
    store.save("recent", query_with("2026-01-01"))
    dumped = store.dumps()
    assert "2026-01-01" in dumped
    parsed = json.loads(dumped)
    assert parsed["queries"][0]["query"] == query_with("2026-01-01")


def test_a_key_that_is_not_text_is_refused():
    store = QueryStore()
    with pytest.raises(MalformedQueryError, match="must be text") as caught:
        store.save("recent", query_with({1: 2}))
    assert caught.value.path == "pipeline[0].$match.created_at.$gt"
    assert "string" in str(caught.value.beanie_hint)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []
