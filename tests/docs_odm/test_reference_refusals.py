"""contracts/reference/odm-read.md, "Параметры методов": the refusals that the
tables name. Each case calls a method with a wrong value and checks the
exception type that the table says (and a part of the text where the table
quotes it)."""

import pytest

from beanie import Document
from beanie.exceptions import (
    CursorError,
    DocumentNotSavedError,
    QueryError,
    UsageError,
)


class RfRefusal(Document):
    name: str
    price: float = 0

    class Settings:
        name = "rf_refusal"


@pytest.fixture
async def world(fresh):
    await fresh(RfRefusal)
    await RfRefusal(name="a", price=1).insert()


def _find(**kwargs):
    return RfRefusal.find(**kwargs)


CASES = [
    (
        "skip negative",
        lambda: _find(skip=-1),
        QueryError,
        "zero or a positive number",
    ),
    ("skip text", lambda: _find(skip="x"), QueryError, "whole number"),
    (
        "limit negative",
        lambda: _find(limit=-1),
        QueryError,
        "zero or a positive number",
    ),
    ("sort int", lambda: _find(sort=5), QueryError, "a sort key is not a int"),
    ("sort empty", lambda: _find(sort=""), QueryError, "needs a field name"),
    (
        "sort direction",
        lambda: RfRefusal.find().sort(("name", 5)),
        QueryError,
        "direction of 1 or -1",
    ),
    (
        "sort none",
        lambda: RfRefusal.find().sort(None),
        QueryError,
        "a sort key is None",
    ),
    (
        "sort twice",
        lambda: RfRefusal.find().sort("name").sort("name"),
        QueryError,
        "merge=True",
    ),
    (
        "bool criterion",
        lambda: RfRefusal.find(True),
        QueryError,
        "got a bool",
    ),
    (
        "sum of a number",
        lambda: RfRefusal.sum(5),
        QueryError,
        "takes a field or an expression",
    ),
    (
        "find criterion None",
        lambda: RfRefusal.find(None),
        QueryError,
        "criterion is None",
    ),
    (
        "distinct key",
        lambda: RfRefusal.distinct(5),
        QueryError,
        "must be text",
    ),
    (
        "paginate limit",
        lambda: RfRefusal.find().sort("name").paginate(limit=0),
        QueryError,
        "limit must be 1 or more",
    ),
    (
        "paginate skip",
        lambda: RfRefusal.find().sort("name").paginate(limit=1, skip=-1),
        QueryError,
        "skip must be 0 or more",
    ),
    (
        "paginate skip and cursor",
        lambda: (
            RfRefusal.find().sort("name").paginate(limit=1, skip=1, cursor="x")
        ),
        QueryError,
        "use one of",
    ),
    (
        "paginate bad cursor",
        lambda: RfRefusal.find().sort("name").paginate(limit=1, cursor="x"),
        CursorError,
        "not a cursor",
    ),
    (
        "inspect limit",
        lambda: RfRefusal.beanie_model.inspect_collection(limit=-1),
        QueryError,
        "must not be negative",
    ),
    (
        "aggregation limit",
        lambda: RfRefusal.aggregate([]).limit(-1),
        QueryError,
        "positive number",
    ),
    (
        "aggregation skip",
        lambda: RfRefusal.aggregate([]).skip("x"),
        QueryError,
        "whole number",
    ),
    (
        "get wrong id type",
        lambda: RfRefusal.get(5),
        QueryError,
        "does not fit the id",
    ),
    (
        "is_same_database",
        lambda: RfRefusal(name="a").is_same_database(5),
        UsageError,
        "compares a document or a query",
    ),
    (
        "to_ref unsaved",
        lambda: RfRefusal(name="a").to_ref(),
        DocumentNotSavedError,
        "without id",
    ),
    (
        "fetch_link of a missing field",
        lambda: RfRefusal(name="a").fetch_link("nope"),
        QueryError,
        "cannot load it",
    ),
    (
        "to_list length",
        lambda: RfRefusal.find().to_list(length=0),
        QueryError,
        "1 or more",
    ),
    (
        "get None",
        lambda: RfRefusal.get(None),
        QueryError,
        "needs an id, got None",
    ),
    (
        "single non dict criterion",
        lambda: RfRefusal.find(5).to_list(),
        QueryError,
        "criterion 1 is int",
    ),
]


async def _run(call):
    result = call()
    if hasattr(result, "__await__"):
        return await result
    if hasattr(result, "to_list"):
        return await result.to_list()
    return result


@pytest.mark.parametrize(
    "label, call, exception, text", CASES, ids=[c[0] for c in CASES]
)
async def test_the_call_is_refused_as_the_table_says(
    world, label, call, exception, text
):
    with pytest.raises(exception, match=text):
        await _run(call)


async def test_a_filter_of_distinct_that_is_not_a_mapping_is_refused_before_the_server(
    world,
):
    # decision 92 B: the type is checked by Beanie, with a hint, and the
    # server is not asked
    with pytest.raises(QueryError) as caught:
        await _run(lambda: RfRefusal.distinct("name", filter=5))
    assert "must be a mapping" in str(caught.value)
    assert caught.value.beanie_hint


async def test_what_the_tables_call_not_checked_is_accepted(world):
    # BEANI-2169: find(fetch_links="x"), with_deleted="x" and nesting_depth="x"
    # are refused at the call now (tests/find_2169)
    # BEANI-2362 (1071 A): get(None) is refused with QueryError now
    assert await RfRefusal.sum("nope") == 0
    assert await RfRefusal.min("nope") is None
    assert await RfRefusal.distinct("nope") == []
    assert await RfRefusal.aggregate([]).to_list() != []
    assert (await RfRefusal.find().sort("nope").to_list()) != []
    page = await RfRefusal.find().paginate(limit=1)
    assert len(page.items) == 1
