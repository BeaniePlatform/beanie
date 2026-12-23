"""`build_aggregation_pipeline()` gives the stages of a query before the
projection: the filter, the sort, the cut; a new list every call, extra stages
at the end, the filter before the links (docs/odm/find.md, "See what a query
sends")."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Shelf(Document):
    label: str = ""


class Product(Document):
    name: str = ""
    price: int = 0
    group: str = ""
    shelf: Link[Shelf] | None = None


@pytest.fixture
async def database():
    async with init(Shelf, Product) as database:
        yield database


def stages_of(query, *extra):
    return query.build_aggregation_pipeline(*extra)


def kinds(stages):
    return [next(iter(stage)) for stage in stages]


def test_nothing_set_gives_an_empty_list(database):
    assert Product.find().build_aggregation_pipeline() == []


def test_a_new_list_every_call_and_the_query_is_unchanged(database):
    query = Product.find(Product.price > 1).sort("price").limit(2)
    first = query.build_aggregation_pipeline()
    first.append({"$junk": 1})
    second = query.build_aggregation_pipeline()
    assert second == [
        {"$match": {"price": {"$gt": 1}}},
        {"$sort": {"price": 1}},
        {"$limit": 2},
    ]


def test_extra_stages_go_in_as_given(database):
    extra = {"$group": {"_id": "$group"}}
    stages = stages_of(Product.find(), extra)
    assert stages == [extra]
    assert stages[0] is extra


def test_one_condition(database):
    stages = stages_of(Product.find(Product.price > 1))
    assert stages == [{"$match": {"price": {"$gt": 1}}}]


def test_several_conditions_are_joined_by_and(database):
    stages = stages_of(Product.find(Product.price > 1, Product.name == "x"))
    assert kinds(stages) == ["$match"]
    assert stages[0]["$match"] == {
        "$and": [{"price": {"$gt": 1}}, {"name": "x"}]
    }


def test_no_condition_gives_no_match(database):
    assert kinds(stages_of(Product.find().sort("price"))) == ["$sort"]


def test_a_match_on_the_document_comes_before_the_links(database):
    query = Product.find(Product.price > 1, fetch_links=True)
    stages = stages_of(query)
    assert "$lookup" in kinds(stages)
    assert kinds(stages)[0] == "$match"
    assert kinds(stages).index("$match") < kinds(stages).index("$lookup")


def test_extra_stage_after_match_and_links(database):
    extra = {"$count": "n"}
    query = Product.find(Product.price > 1, fetch_links=True)
    stages = stages_of(query, extra)
    assert stages[-1] is extra
    assert kinds(stages)[0] == "$match"
    assert "$lookup" in kinds(stages)


def test_several_text_conditions_are_one_match_that_comes_first(database):
    stages = stages_of(
        Product.find(
            {"$text": {"$search": "tea"}},
            {"$text": {"$search": "coffee"}},
            Product.price > 1,
        )
    )

    assert stages == [
        {
            "$match": {
                "$and": [
                    {"$text": {"$search": "tea"}},
                    {"$text": {"$search": "coffee"}},
                ]
            }
        },
        {"$match": {"price": {"$gt": 1}}},
    ]
