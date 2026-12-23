"""docs/odm/aggregate.md, the sentences about `$out` and `$merge`, the
expression argument of `sum()`, the whole numbers of `skip()` and `limit()`,
the scope of a find query and the key of `distinct()`: each is run on a real
server first and then looked up in the page (BEANI-2362: Q-F29 a to e)."""

from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "aggregate.md"

OUT_LAST = (
    "`$out` and `$merge` have to be the last stage of your pipeline. A "
    "`projection_model`, `sort()`, `skip()` or `limit()` on the aggregation query would "
    "add stages after them, so the query raises `QueryError` when it runs. A "
    "`$out` or `$merge` that is not the last stage of your own list is "
    "refused by the server."
)
EXPRESSION = (
    "`sum()`, `avg()`, `min()` and `max()` also take an expression: "
    "`Product.sum(Product.price * 2)`. A number raises `QueryError` that "
    "points to `count()`, and so does anything else that is not a field, a "
    "name or an expression (`None`, a list, a dict)."
)
WHOLE_NUMBERS = (
    "`skip()` and `limit()` take a whole number, zero or more. A negative "
    "number, a float, a text or `True` raises `QueryError` at the call, and "
    "`0` or `None` leaves the value unset. `clear_skip()` and "
    "`clear_limit()` remove it, as `clear_sort()` removes the sort."
)
SCOPE = (
    "On a find query, the `sort()`, `skip()` and `limit()` of the query cut "
    "the documents before `sum()`, `avg()`, `min()`, `max()` and "
    "`aggregate()` work on them, so "
    '`Product.find().sort("-price").limit(3).sum(Product.price)` adds up the '
    "three dearest products. `distinct()` ignores them. The scope of the "
    "query is the same for all of them: a soft deleted document and the "
    "documents of a child class are left out, and `with_deleted=True` or "
    "`with_children=True` on the query brings them in."
)
DISTINCT_KEY = (
    "The key is a text or a field of the model. `Product.distinct("
    'Product.category)` is the same as `distinct("category")`, and a field '
    "with an alias gives its stored name. Any other key (`distinct(5)`, "
    "`distinct(None)`) raises `QueryError` at the call."
)


class Biscuit(Document):
    name: str
    price: float
    full: str = Field(default="", alias="fn")

    class Settings:
        name = "doc_aggregate_sentences_biscuit"


class BiscuitName(BaseModel):
    name: str


class Parcel(Document):
    weight: float
    note: str = ""

    class Settings:
        name = "doc_aggregate_sentences_parcel"
        use_soft_delete = True


class Vehicle(Document):
    wheels: int

    class Settings:
        is_root = True
        name = "doc_aggregate_sentences_vehicle"


class Car(Vehicle):
    pass


def text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


@pytest.fixture
async def biscuits(fresh: Any) -> None:
    await fresh(Biscuit)
    await Biscuit.insert_many(
        [
            Biscuit(
                name=f"b{number}", price=float(number + 1), fn=f"f{number}"
            )
            for number in range(5)
        ]
    )


async def test_out_and_merge_must_be_the_last_stage(biscuits: None):
    for stage in (
        {"$out": "doc_aggregate_sentences_out"},
        {"$merge": {"into": "doc_aggregate_sentences_out"}},
    ):
        for step in (
            lambda query: query.sort("name"),
            lambda query: query.skip(1),
            lambda query: query.limit(1),
        ):
            with pytest.raises(QueryError, match="has to be the final stage"):
                await step(Biscuit.aggregate([stage])).to_list()
        with pytest.raises(QueryError, match="has to be the final stage"):
            await Biscuit.aggregate(
                [stage], projection_model=BiscuitName
            ).to_list()
    with pytest.raises(BeanieError) as refused:
        await Biscuit.aggregate(
            [{"$out": "doc_aggregate_sentences_out"}, {"$match": {}}]
        ).to_list()
    assert refused.value.__cause__.code == 40601
    assert OUT_LAST in text()


async def test_sum_takes_an_expression_and_refuses_what_is_no_field(
    biscuits: None,
):
    assert await Biscuit.sum(Biscuit.price * 2) == pytest.approx(30.0)
    assert await Biscuit.find(Biscuit.price > 3).avg(
        Biscuit.price + 1
    ) == pytest.approx(5.5)
    for function in (Biscuit.sum, Biscuit.avg, Biscuit.min, Biscuit.max):
        for refused in (5, 1.5, None, ["price"], {"a": 1}):
            with pytest.raises(QueryError):
                await function(refused)
        with pytest.raises(QueryError, match=r"count\(\)"):
            await function(5)
    assert EXPRESSION in text()


def test_skip_and_limit_of_an_aggregation_take_whole_numbers(
    biscuits: None,
):
    query = Biscuit.aggregate([{"$match": {}}])
    for refused in (-1, 1.5, "a", True):
        with pytest.raises(QueryError):
            query.skip(refused)
        with pytest.raises(QueryError):
            query.limit(refused)
    assert query.skip(2).skip(0).get_aggregation_pipeline() == [{"$match": {}}]
    assert query.limit(2).limit(None).get_aggregation_pipeline() == [
        {"$match": {}}
    ]
    cut = query.skip(2).limit(3)
    assert cut.clear_skip().get_aggregation_pipeline() == [
        {"$match": {}},
        {"$limit": 3},
    ]
    assert cut.clear_limit().get_aggregation_pipeline() == [
        {"$match": {}},
        {"$skip": 2},
    ]
    assert WHOLE_NUMBERS in text()


async def test_the_cut_of_a_find_query_counts_for_the_four_and_not_for_distinct(
    biscuits: None,
):
    query = Biscuit.find().sort("-price").skip(1).limit(2)
    assert await query.sum(Biscuit.price) == pytest.approx(7.0)
    assert await query.avg(Biscuit.price) == pytest.approx(3.5)
    assert await query.min(Biscuit.price) == pytest.approx(3.0)
    assert await query.max(Biscuit.price) == pytest.approx(4.0)
    group = {"$group": {"_id": None, "total": {"$sum": "$price"}}}
    assert await query.aggregate([group]).to_list() == [
        {"_id": None, "total": 7.0}
    ]
    assert sorted(await query.distinct("name")) == [
        "b0",
        "b1",
        "b2",
        "b3",
        "b4",
    ]
    top = Biscuit.find().sort("-price").limit(3)
    assert await top.sum(Biscuit.price) == pytest.approx(12.0)
    assert SCOPE in text()


async def test_the_scope_of_a_find_query_is_the_same_for_the_four(fresh: Any):
    await fresh(Parcel, Vehicle, Car)
    kept = await Parcel(weight=2.0).insert()
    gone = await Parcel(weight=4.0).insert()
    await gone.delete()
    await Vehicle(wheels=2).insert()
    await Car(wheels=4).insert()
    group = {"$group": {"_id": None, "total": {"$sum": "$weight"}}}
    assert kept.id != gone.id
    assert await Parcel.find().sum(Parcel.weight) == 2.0
    assert await Parcel.find(with_deleted=True).sum(Parcel.weight) == 6.0
    assert await Parcel.find().min(Parcel.weight) == 2.0
    assert await Parcel.find(with_deleted=True).max(Parcel.weight) == 4.0
    assert await Parcel.find().avg(Parcel.weight) == 2.0
    assert await Parcel.find(with_deleted=True).avg(Parcel.weight) == 3.0
    assert await Parcel.find().aggregate([group]).to_list() == [
        {"_id": None, "total": 2.0}
    ]
    assert await Parcel.find(with_deleted=True).aggregate(
        [group]
    ).to_list() == [{"_id": None, "total": 6.0}]
    assert await Parcel.find().distinct("weight") == [2.0]
    assert sorted(await Parcel.find(with_deleted=True).distinct("weight")) == [
        2.0,
        4.0,
    ]
    wheels = {"$group": {"_id": None, "total": {"$sum": "$wheels"}}}
    assert await Car.find().sum(Car.wheels) == 4
    assert await Vehicle.find().sum(Vehicle.wheels) == 2
    assert await Vehicle.find(with_children=True).sum(Vehicle.wheels) == 6
    assert await Vehicle.find().aggregate([wheels]).to_list() == [
        {"_id": None, "total": 2}
    ]
    assert await Vehicle.find(with_children=True).aggregate(
        [wheels]
    ).to_list() == [{"_id": None, "total": 6}]
    assert sorted(
        await Vehicle.find(with_children=True).distinct("wheels")
    ) == [
        2,
        4,
    ]


async def test_distinct_takes_a_field_of_the_model_as_its_key(biscuits: None):
    assert sorted(await Biscuit.distinct(Biscuit.name)) == sorted(
        await Biscuit.distinct("name")
    )
    assert sorted(await Biscuit.distinct(Biscuit.full)) == [
        "f0",
        "f1",
        "f2",
        "f3",
        "f4",
    ]
    assert sorted(await Biscuit.find().distinct(Biscuit.full)) == sorted(
        await Biscuit.distinct("fn")
    )
    with pytest.raises(QueryError):
        await Biscuit.distinct("full")
    for refused in (5, None):
        with pytest.raises(QueryError):
            await Biscuit.distinct(refused)
    assert DISTINCT_KEY in text()
