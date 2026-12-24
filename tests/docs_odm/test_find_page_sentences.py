"""docs/odm/find.md, the sentences about what a comparison gives when it is
tested, the operators that take a list, chaining `find`, the awaited upsert
and `Settings.projection`: each sentence is run on a real server first and
then looked up in the page (BEANI-2362: F6, F7, F13, F20, F21, F35 and the
sentence on `Settings.projection`)."""

import inspect
import operator
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import NotSupportedError, QueryError
from beanie.operators import All, In, NotIn, Set
from beanie.queries import FindMany, FindOne, UpdateMany
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "find.md"

COMPARISON = (
    "Testing any comparison of a field against a value (`==`, `!=`, `<`, "
    "`<=`, `>`, `>=`) raises `QueryError`, so a chain of two comparisons is "
    "refused too, because it would keep only the second bound (comparing two "
    "fields with `==` or `!=` checks whether they name the same field; to "
    "check a field name against text, use `str(Product.name)`)."
)
AND_WITH_A_FIELD = (
    "`1 & b` with a field `b` raises `QueryError` (a `TypeError` too), and "
    "so does `(a > 1) & b`: the text says that each comparison needs its own "
    "parentheses."
)
LIST_OPERATORS = (
    "`In`, `NotIn` and `All` with a text, bytes, a number or `None` raise "
    "`QueryError` in the constructor (`In` and `NotIn` refuse a dict too); a "
    "tuple, a set or a range works like a list"
)
UNAWAITED_READ = (
    "A read query (`find`, `find_one`, `aggregate`) that was not awaited is "
    "not its result. Its truth value, a plain `for` loop, `len()` and an "
    "index such as `[0]` raise `QueryError` with a hint to `await` it."
)
SORT_EXCEPTION = (
    "except `sort`: a `sort` named in a later `find` adds its keys after the "
    "earlier ones, and a field that is already in the sort raises "
    "`QueryError` (see [Changing the sort of a query]"
    "(#changing-the-sort-of-a-query))"
)
WHICH_QUERY = (
    "Call `find()` or `find_many()` on a `FindMany` query and `find_one()` "
    "on a `FindOne` query to add criteria: a `FindMany` has no `find_one()`, "
    "and a `FindOne` has no `find()` and no `find_many()`."
)
UPSERT_ROWS = (
    "| `find(...).upsert(...)` | `UpdateMany` | a `WriterResult` "
    "(with `upserted_id` set when `on_insert` was inserted) |\n"
    "| `find_one(...).upsert(...)` | `UpdateOne` | a `WriterResult` "
    "(with `upserted_id` set when `on_insert` was inserted) |"
)
SETTINGS_PROJECTION = (
    "A class can name the fields that a read asks for in "
    "`Settings.projection`, a dict of stored names such as "
    '`{"name": 1}`. A read that builds that class (the document itself, or '
    "a model used as `projection_model`) asks the server for those fields "
    "only, and a field that is not in the dict holds its default. A class "
    "of an inheritance family cannot set it: `init_beanie` raises "
    "`NotSupportedError`."
)


class ShopItem(Document):
    name: str
    price: float = 0.0
    tags: list[str] = []

    class Settings:
        name = "doc_find_sentences_item"


class ShopItemNamed(Document):
    name: str
    price: float = 0.0

    class Settings:
        name = "doc_find_sentences_item_named"
        projection = {"name": 1}


class PricedView(BaseModel):
    name: str = "unread"
    price: float = -1.0

    class Settings:
        projection = {"price": 1}


class VehicleBase(Document):
    name: str

    class Settings:
        is_root = True
        name = "doc_find_sentences_vehicle"


class VehicleWithProjection(VehicleBase):
    class Settings:
        projection = {"name": 1}


def text() -> str:
    return PAGE.read_text(encoding="utf8")


async def test_a_comparison_against_a_value_has_no_truth_value(
    fresh: Any,
):
    await fresh(ShopItem)
    assert issubclass(QueryError, TypeError)
    assert bool(ShopItem.name == ShopItem.name) is True
    assert bool(ShopItem.name != ShopItem.price) is True
    for compared in (
        lambda: ShopItem.name == "a",
        lambda: ShopItem.name != "a",
        lambda: ShopItem.price > 5,
        lambda: ShopItem.price >= 5,
        lambda: ShopItem.price < 5,
        lambda: ShopItem.price <= 5,
    ):
        with pytest.raises(QueryError):
            bool(compared())
    with pytest.raises(QueryError):
        _ = ShopItem.name in ["a", "b"]
    with pytest.raises(QueryError):
        bool(1 < ShopItem.price < 10)
    assert COMPARISON in text()
    assert "always true when you test it" not in text()


async def test_and_with_a_field_raises_query_error_and_says_parentheses(
    fresh: Any,
):
    await fresh(ShopItem)
    with pytest.raises(QueryError, match="parentheses"):
        operator.and_(1, ShopItem.price)
    with pytest.raises(QueryError, match="parentheses"):
        operator.and_(ShopItem.price > 1, ShopItem.name)
    assert AND_WITH_A_FIELD in text()
    assert "fails in Python itself" not in text()


async def test_the_operators_that_take_a_list_refuse_what_the_code_refuses(
    fresh: Any,
):
    await fresh(ShopItem)
    for each in (In, NotIn, All):
        for refused in ("ab", 5, None, b"x"):
            with pytest.raises(QueryError):
                each(ShopItem.tags, refused)
        for accepted in ([1], (1, 2), {1, 2}, range(3)):
            each(ShopItem.tags, accepted)
    for each in (In, NotIn):
        with pytest.raises(QueryError):
            each(ShopItem.tags, {"a": 1})
    assert LIST_OPERATORS in text()
    assert "with a value that is not a list raise" not in text()


def use_as_a_result(query: Any) -> None:
    for use in (
        lambda: bool(query),
        lambda: [row for row in query],
        lambda: len(query),
        lambda: query[0],
    ):
        with pytest.raises(QueryError) as caught:
            use()
        assert "await" in str(caught.value.beanie_hint)


async def test_a_read_query_that_was_not_awaited_is_not_its_result(
    fresh: Any,
):
    await fresh(ShopItem)
    use_as_a_result(ShopItem.find())
    use_as_a_result(ShopItem.find_one())
    use_as_a_result(ShopItem.aggregate([{"$match": {}}]))
    assert UNAWAITED_READ in text()


async def test_a_later_find_adds_the_sort_keys_and_refuses_a_repeated_field(
    fresh: Any,
):
    await fresh(ShopItem)
    query = ShopItem.find(sort="name")
    added = query.find(sort="price")
    assert added.build_aggregation_pipeline()[0]["$sort"] == {
        "name": 1,
        "price": 1,
    }
    with pytest.raises(QueryError, match="already has the field 'name'"):
        query.find(sort="-name")
    assert SORT_EXCEPTION in text()


def test_each_query_type_has_the_find_call_that_the_page_names():
    assert hasattr(FindMany, "find")
    assert hasattr(FindMany, "find_many")
    assert not hasattr(FindMany, "find_one")
    assert hasattr(FindOne, "find_one")
    assert not hasattr(FindOne, "find")
    assert not hasattr(FindOne, "find_many")
    assert WHICH_QUERY in text()
    assert "`query.find_one(...)`)" not in text()


async def test_an_awaited_upsert_gives_writer_result_with_upserted_id(
    fresh: Any,
):
    await fresh(ShopItem)
    matched = ShopItem(name="Milka")
    await matched.insert()
    for query in (ShopItem.find, ShopItem.find_one):
        inserted = ShopItem(name="Twix")
        found = await query(ShopItem.name == "Milka").upsert(
            Set({ShopItem.price: 3}), on_insert=inserted
        )
        assert type(found).__name__ == "WriterResult"
        assert found.upserted_id is None
        found = await query(ShopItem.name == "Twix").upsert(
            Set({ShopItem.price: 3}), on_insert=inserted
        )
        assert type(found).__name__ == "WriterResult"
        assert found.upserted_id == inserted.id
        assert (await ShopItem.get(inserted.id)).name == "Twix"
        await ShopItem.find(ShopItem.name == "Twix").delete()
    assert UPSERT_ROWS in text()
    assert (
        "| `find(...).update(...)`, `find(...).update_many(...)`, `find(...).upsert(...)`,"
        not in text()
    )


def test_find_many_upsert_has_a_return_annotation():
    annotation = inspect.signature(FindMany.upsert).return_annotation
    assert annotation in (UpdateMany, "UpdateMany")


async def test_settings_projection_limits_the_fields_that_a_read_asks_for(
    fresh: Any,
):
    await fresh(ShopItemNamed)
    collection = ShopItemNamed.get_pymongo_collection()
    await collection.insert_one({"name": "a", "price": 5.0})
    own = await ShopItemNamed.find().to_list()
    assert [(row.name, row.price) for row in own] == [("a", 0.0)]
    viewed = await ShopItemNamed.find().project(PricedView).to_list()
    assert [(row.name, row.price) for row in viewed] == [("unread", 5.0)]
    assert text().count(SETTINGS_PROJECTION) == 1


async def test_settings_projection_is_refused_for_a_class_of_a_family(
    fresh: Any,
):
    with pytest.raises(NotSupportedError, match=r"Settings\.projection"):
        await fresh(VehicleBase, VehicleWithProjection)
