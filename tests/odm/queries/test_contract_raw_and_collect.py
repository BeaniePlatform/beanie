"""Contract tests for `.raw()` and `on_error`: invalid projection types,
non-enum `on_error` values (including raw strings), unsupported combinations
such as `find_one(on_error=...)`, `.raw()` + `COLLECT`, `async for` /
`first_or_none()` / `paginate()` on `COLLECT` or `.raw()`, and writes on
raw/collect queries all fail loudly with `QueryError` and a hint."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import OnError
from tests.support.database import init

pytestmark = pytest.mark.contract


class EntryProjection(BaseModel):
    label: str


class Entry(Document):
    label: str
    value: int = 0


class SoftEntry(Document):
    label: str
    value: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Entry, SoftEntry) as database:
        yield database


@pytest.mark.parametrize(
    "bad_projection, expected_msg, expected_hint",
    [
        (123, "raw()", "dict"),
        ("label", "raw()", "dict"),
        (["label"], "raw()", "dict"),
        (True, "raw()", "dict"),
        (EntryProjection, "raw()", "project(EntryProjection)"),
        ({1: 1}, "raw()", "str"),
    ],
    ids=["int", "str", "list", "bool", "pydantic_model", "non_str_key"],
)
def test_raw_rejects_invalid_projection_on_find_many_and_find_one(
    database, bad_projection, expected_msg, expected_hint
):
    with pytest.raises(QueryError) as many_caught:
        Entry.find().raw(bad_projection)
    assert expected_msg in str(many_caught.value)
    assert "projection" in str(many_caught.value)
    assert expected_hint in (many_caught.value.beanie_hint or "")

    with pytest.raises(QueryError) as one_caught:
        Entry.find_one().raw(bad_projection)
    assert expected_msg in str(one_caught.value)
    assert "projection" in str(one_caught.value)
    assert expected_hint in (one_caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "bad_mode",
    ["collect", "strict", "COLLECT", 1, True, object()],
    ids=["str_collect", "str_strict", "str_upper", "int", "bool", "object"],
)
def test_find_rejects_non_enum_on_error_loudly(database, bad_mode):
    for build in (
        lambda: Entry.find(on_error=bad_mode),
        lambda: Entry.find_many(on_error=bad_mode),
        lambda: Entry.find_all(on_error=bad_mode),
        lambda: Entry.find().find(on_error=bad_mode),
    ):
        with pytest.raises(QueryError) as caught:
            build()
        assert "on_error" in str(caught.value)
        assert "OnError" in str(caught.value)
        assert "OnError" in (caught.value.beanie_hint or "")


def test_find_one_refuses_on_error(database):
    with pytest.raises(QueryError) as caught:
        Entry.find_one(on_error=OnError.COLLECT)
    assert "find_one" in str(caught.value)
    assert "on_error" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "find(" in hint
    assert "raw()" in hint


def test_raw_and_collect_cannot_be_combined(database):
    with pytest.raises(QueryError) as collect_then_raw:
        Entry.find(on_error=OnError.COLLECT).raw()
    assert "raw" in str(collect_then_raw.value)
    assert "on_error" in str(collect_then_raw.value)
    assert "raw()" in (collect_then_raw.value.beanie_hint or "")

    with pytest.raises(QueryError) as raw_then_collect:
        Entry.find().raw().find(on_error=OnError.COLLECT)
    assert "raw" in str(raw_then_collect.value)
    assert "on_error" in str(raw_then_collect.value)
    assert "raw()" in (raw_then_collect.value.beanie_hint or "")


async def test_collect_refuses_async_for_and_first_or_none(database):
    query = Entry.find(on_error=OnError.COLLECT)

    with pytest.raises(QueryError) as iter_caught:
        async for _ in query:
            pass
    assert "COLLECT" in str(iter_caught.value)
    assert "to_list()" in (iter_caught.value.beanie_hint or "")

    with pytest.raises(QueryError) as first_caught:
        await query.first_or_none()
    assert "COLLECT" in str(first_caught.value)
    assert "to_list()" in (first_caught.value.beanie_hint or "")


async def test_paginate_refuses_raw_and_collect(database):
    with pytest.raises(QueryError) as collect_caught:
        await Entry.find(on_error=OnError.COLLECT).paginate(limit=2)
    assert "paginate" in str(collect_caught.value)
    assert "COLLECT" in str(collect_caught.value)
    assert "to_list()" in (collect_caught.value.beanie_hint or "")

    with pytest.raises(QueryError) as raw_caught:
        await Entry.find().raw().paginate(limit=2)
    assert "paginate" in str(raw_caught.value)
    assert "raw" in str(raw_caught.value)
    assert "limit" in (raw_caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "call, option_word, hint_word",
    [
        (lambda: Entry.find().raw().delete(), "raw", "raw()"),
        (
            lambda: (
                Entry.find().raw({"label": 1}).update({"$set": {"value": 1}})
            ),
            "raw",
            "raw()",
        ),
        (
            lambda: (
                Entry.find()
                .raw()
                .upsert({"$set": {"value": 1}}, on_insert=Entry(label="new"))
            ),
            "raw",
            "raw()",
        ),
        (
            lambda: SoftEntry.find(with_deleted=True).raw().restore(),
            "raw",
            "raw()",
        ),
        (lambda: Entry.find_one().raw().delete(), "raw", "raw()"),
        (
            lambda: Entry.find_one().raw().update({"$set": {"value": 1}}),
            "raw",
            "raw()",
        ),
        (
            lambda: (
                Entry.find_one()
                .raw()
                .upsert({"$set": {"value": 1}}, on_insert=Entry(label="new"))
            ),
            "raw",
            "raw()",
        ),
        (
            lambda: Entry.find_one().raw().replace_one(Entry(label="new")),
            "raw",
            "raw()",
        ),
        (
            lambda: SoftEntry.find_one(with_deleted=True).raw().restore(),
            "raw",
            "raw()",
        ),
        (
            lambda: Entry.find(on_error=OnError.COLLECT).delete(),
            "on_error",
            "on_error",
        ),
        (
            lambda: Entry.find(on_error=OnError.COLLECT).update(
                {"$set": {"value": 1}}
            ),
            "on_error",
            "on_error",
        ),
        (
            lambda: Entry.find(on_error=OnError.COLLECT).upsert(
                {"$set": {"value": 1}}, on_insert=Entry(label="new")
            ),
            "on_error",
            "on_error",
        ),
        (
            lambda: SoftEntry.find(
                with_deleted=True, on_error=OnError.COLLECT
            ).restore(),
            "on_error",
            "on_error",
        ),
    ],
    ids=[
        "many_raw_delete",
        "many_raw_update",
        "many_raw_upsert",
        "many_raw_restore",
        "one_raw_delete",
        "one_raw_update",
        "one_raw_upsert",
        "one_raw_replace_one",
        "one_raw_restore",
        "many_collect_delete",
        "many_collect_update",
        "many_collect_upsert",
        "many_collect_restore",
    ],
)
def test_writes_refuse_raw_and_collect_queries(
    database, call, option_word, hint_word
):
    with pytest.raises(QueryError) as caught:
        call()
    assert option_word in str(caught.value)
    assert hint_word in (caught.value.beanie_hint or "")
