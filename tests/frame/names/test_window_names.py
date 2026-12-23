"""Text names are checked in two more places: the sort and partition_by of
`.over(...)`, and the keys of `filter({...})` (docs/frame/errors.md "Names").
The rule is the one of every step: a name is a field of the model or a column
of an earlier step."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class FramePrice(Document):
    ticker: str
    day: int
    price: float | None = None
    volume: int | None = None


@pytest.fixture
async def database():
    async with init(FramePrice) as database:
        yield database


def prices():
    return FramePrice.find().frame()


@pytest.mark.parametrize(
    "make",
    [
        lambda: agg.Sum("price").over(sort="dya", window="running"),
        lambda: agg.Rank().over(sort="-dya"),
        lambda: agg.Shift("price").over(sort="dya"),
        lambda: agg.ExpMovingAvg("price", n=3).over(sort="dya"),
        lambda: agg.Sum("price").over(
            sort="day", window=agg.Range(-1, 0), partition_by="tickr"
        ),
        lambda: agg.Rank().over(sort="day", partition_by=["ticker", "volum"]),
        lambda: agg.Sum("price").over(partition_by="tickr", window="all"),
    ],
)
def test_a_typo_in_a_window_is_refused(database, make):
    with pytest.raises(QueryError, match="did you mean"):
        prices().with_columns(w=make())


def test_the_hint_names_the_closest_field(database):
    with pytest.raises(QueryError, match="did you mean 'day'"):
        prices().with_columns(w=agg.Rank().over(sort="dya"))


def test_real_names_pass_in_every_form(database):
    assert (
        prices().with_columns(
            a=agg.Rank().over(
                sort=FramePrice.day, partition_by=FramePrice.ticker
            ),
            b=agg.Sum("price").over(
                sort=["-day", "ticker"],
                partition_by=["ticker", FramePrice.volume],
            ),
            c=agg.Sum("price").over(window="all"),
        )
    ).get_aggregation_pipeline() == [
        {
            "$setWindowFields": {
                "partitionBy": "$ticker",
                "sortBy": {"day": 1},
                "output": {"a": {"$rank": {}}},
            }
        },
        {
            "$setWindowFields": {
                "partitionBy": {"ticker": "$ticker", "volume": "$volume"},
                "sortBy": {"day": -1, "ticker": 1},
                "output": {"b": {"$sum": "$price"}},
            }
        },
        {
            "$setWindowFields": {
                "output": {
                    "c": {
                        "$sum": "$price",
                        "window": {"documents": ["unbounded", "unbounded"]},
                    }
                }
            }
        },
    ]


def test_a_column_of_an_earlier_step_is_a_name(database):
    built = (
        prices()
        .with_columns(place=agg.Rank().over(sort="day"))
        .with_columns(again=agg.Rank().over(sort="place"))
    )
    assert len(built.get_aggregation_pipeline()) == 2


def test_a_column_of_a_group_is_a_name(database):
    assert (
        prices()
        .group_by("ticker")
        .agg(n=agg.Count())
        .with_columns(r=agg.Rank().over(sort="-n"))
    ).get_aggregation_pipeline() == [
        {"$group": {"_id": {"ticker": "$ticker"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "ticker": "$_id.ticker", "n": "$n"}},
        {
            "$setWindowFields": {
                "sortBy": {"n": -1},
                "output": {"r": {"$rank": {}}},
            }
        },
    ]


def test_a_column_that_a_group_dropped_is_not(database):
    with pytest.raises(QueryError):
        prices().group_by("ticker").agg(n=agg.Count()).with_columns(
            r=agg.Rank().over(sort="day")
        )


def test_unknown_columns_are_not_checked(database):
    assert (
        prices()
        .raw_stage({"$match": {}})
        .with_columns(
            r=agg.Rank().over(sort="whatever", partition_by="anything")
        )
    ).get_aggregation_pipeline() == [
        {"$match": {}},
        {
            "$setWindowFields": {
                "partitionBy": "$anything",
                "sortBy": {"whatever": 1},
                "output": {"r": {"$rank": {}}},
            }
        },
    ]


def test_a_typo_in_a_filter_key_is_refused(database):
    with pytest.raises(QueryError, match="did you mean 'ticker'"):
        prices().filter({"tickr": "A"})


@pytest.mark.parametrize("operator", ["$and", "$or", "$nor"])
def test_a_typo_inside_a_logical_operator_is_refused(database, operator):
    query = {operator: [{"ticker": "A"}, {"dya": {"$gt": 1}}]}
    with pytest.raises(QueryError, match="did you mean 'day'"):
        prices().filter(query)


def test_a_typo_in_a_nested_logical_operator_is_refused(database):
    query = {"$or": [{"ticker": "A"}, {"$and": [{"day": 1}, {"prise": 1}]}]}
    with pytest.raises(QueryError, match="did you mean 'price'"):
        prices().filter(query)


def test_a_dotted_key_checks_its_first_part(database):
    with pytest.raises(QueryError):
        prices().filter({"tickr.x": 1})


@pytest.mark.parametrize(
    "query",
    [
        {"ticker": "A"},
        {"day": {"$gt": 1, "$lt": 9}},
        {"$expr": {"$gt": ["$price", 1]}},
        {"_id": {"$exists": True}},
        {"$or": [{"ticker": "A"}, {"price": None}]},
        {"price": {"$exists": False}},
    ],
)
def test_a_filter_with_real_names_builds(database, query):
    assert prices().filter(query).get_aggregation_pipeline() == [
        {"$match": query}
    ]


def test_a_filter_on_a_column_of_an_earlier_step_is_accepted(database):
    assert (
        prices()
        .group_by("ticker")
        .agg(n=agg.Count())
        .filter({"n": {"$gt": 1}})
    ).get_aggregation_pipeline() == [
        {"$group": {"_id": {"ticker": "$ticker"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "ticker": "$_id.ticker", "n": "$n"}},
        {"$match": {"n": {"$gt": 1}}},
    ]
    assert (
        prices()
        .with_columns(r=agg.Rank().over(sort="day"))
        .filter({"r": {"$lte": 2}})
    ).get_aggregation_pipeline() == [
        {
            "$setWindowFields": {
                "sortBy": {"day": 1},
                "output": {"r": {"$rank": {}}},
            }
        },
        {"$match": {"r": {"$lte": 2}}},
    ]


def test_a_filter_on_a_column_that_is_gone(database):
    with pytest.raises(QueryError, match="did you mean 'n'"):
        prices().group_by("ticker").agg(n=agg.Count()).filter({"nn": 1})


def test_unknown_columns_are_not_checked_in_a_filter(database):
    assert (
        prices().raw_stage({"$match": {}}).filter({"anything": 1})
    ).get_aggregation_pipeline() == [
        {"$match": {}},
        {"$match": {"anything": 1}},
    ]


def test_operator_objects_and_expressions_still_pass(database):
    assert (
        prices()
        .filter(FramePrice.ticker == "A")
        .filter(agg.Col("price") > 1)
        .filter({"day": 1})
    ).get_aggregation_pipeline() == [
        {
            "$match": {
                "$and": [
                    {"ticker": "A"},
                    {"$expr": {"$gt": ["$price", 1]}},
                    {"day": 1},
                ]
            }
        }
    ]
