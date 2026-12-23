"""Feature tests for running queries through QueryRunner on a real database.

Everything a query does passes through the data service, so the policy applies
and every answer records how it was obtained.
"""

import datetime as dt
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import PolicyError, QueryError
from beanie.platform.access import Mode, Name, Prefix
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Customer(Document):
    id: int
    name: str = ""
    country: str = ""

    class Settings:
        name = "customers"


class Order(Document):
    customer_id: int | None = None
    plan: str = ""
    amount: int = 0
    created_at: dt.datetime | None = None
    items: list[dict[str, Any]] = []

    class Settings:
        name = "orders"


MODELS = {"customers": Customer, "orders": Order}

PLANS = ["free", "pro", "pro", "team", "free", "pro"]


@pytest.fixture
async def shop():
    async with scratch_database("query_run") as database:
        await init_on(database, Customer, Order)
        await database["customers"].insert_many(
            [
                {
                    "_id": i,
                    "name": f"customer_{i}",
                    "country": "DE" if i % 2 else "FR",
                }
                for i in range(6)
            ]
        )
        await database["orders"].insert_many(
            [
                {
                    "customer_id": i,
                    "plan": PLANS[i],
                    "amount": 10 * (i + 1),
                    "created_at": dt.datetime(2024, 1 + i // 2, 5 + i, 12, 0),
                    "items": [
                        {"sku": "alpha", "qty": 1},
                        {"sku": "beta", "qty": i},
                    ],
                }
                for i in range(6)
            ]
        )
        yield database


def make_runner(database, **options) -> QueryRunner:
    policy = Policy(mode=options.pop("mode", Mode.READ_ONLY), **options)
    return QueryRunner(DataService(database, policy, models=MODELS))


async def test_revenue_by_plan(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$group": {
                        "_id": "$plan",
                        "orders": {"$sum": 1},
                        "revenue": {"$sum": "$amount"},
                    }
                },
                {"$sort": {"revenue": -1}},
            ],
        }
    )
    by_plan = {doc["_id"]: doc for doc in result.page.documents}
    assert by_plan["pro"] == {"_id": "pro", "orders": 3, "revenue": 110}
    assert by_plan["free"] == {"_id": "free", "orders": 2, "revenue": 60}
    assert by_plan["team"] == {"_id": "team", "orders": 1, "revenue": 40}
    assert result.page.documents[0]["_id"] == "pro"


async def test_the_answer_says_how_it_was_obtained(shop):
    result = await make_runner(shop).run(
        {"collection": "orders", "pipeline": [{"$count": "total"}]}
    )
    data = result.to_dict()
    assert data["documents"] == [{"total": 6}]
    assert data["query"]["pipeline"] == [{"$count": "total"}]
    assert data["query"]["collection"] == "orders"
    assert data["query"]["reads"] == ["orders"]
    assert data["exact"] is True


async def test_sampled_answers_are_marked_inexact(shop):
    result = await make_runner(shop).run(
        {"collection": "orders", "pipeline": [{"$sample": {"size": 3}}]}
    )
    assert result.to_dict()["exact"] is False
    assert len(result.page.documents) == 3


async def test_truncated_answers_are_marked_inexact(shop):
    result = await make_runner(shop, default_limit=2).run(
        {"collection": "orders"}
    )
    assert result.page.truncated
    assert result.to_dict()["exact"] is False


async def test_joins_follow_references(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "customers",
                        "localField": "customer_id",
                        "foreignField": "_id",
                        "as": "customer",
                    }
                },
                {"$unwind": "$customer"},
                {
                    "$group": {
                        "_id": "$customer.country",
                        "revenue": {"$sum": "$amount"},
                    }
                },
            ],
        }
    )
    totals = {doc["_id"]: doc["revenue"] for doc in result.page.documents}
    assert totals == {"DE": 120, "FR": 90}
    assert result.query.reads == ("orders", "customers")


async def test_dates_are_written_as_extended_json(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$match": {
                        "created_at": {
                            "$gte": {"$date": "2024-02-01T00:00:00Z"}
                        }
                    }
                },
                {"$count": "total"},
            ],
        }
    )
    assert result.page.documents == [{"total": 4}]


async def test_time_series(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$group": {
                        "_id": {
                            "$dateTrunc": {
                                "date": "$created_at",
                                "unit": "month",
                            }
                        },
                        "revenue": {"$sum": "$amount"},
                    }
                },
                {"$sort": {"_id": 1}},
            ],
        }
    )
    assert [doc["revenue"] for doc in result.page.documents] == [30, 70, 110]
    assert result.page.documents[0]["_id"] == dt.datetime(2024, 1, 1)


async def test_unwind_and_count_by_value(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {"$unwind": "$items"},
                {"$sortByCount": "$items.sku"},
            ],
        }
    )
    assert {doc["_id"]: doc["count"] for doc in result.page.documents} == {
        "alpha": 6,
        "beta": 6,
    }


async def test_facets(shop):
    result = await make_runner(shop).run(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$facet": {
                        "total": [{"$count": "count"}],
                        "plans": [{"$sortByCount": "$plan"}, {"$limit": 1}],
                    }
                }
            ],
        }
    )
    (document,) = result.page.documents
    assert document["total"] == [{"count": 6}]
    assert document["plans"][0]["_id"] == "pro"


async def test_a_bad_shape_is_a_query_error(shop):
    with pytest.raises(QueryError, match=r"pipeline\[0\]") as err:
        await make_runner(shop).run(
            {"collection": "orders", "pipeline": ["not_a_stage"]}
        )
    assert (
        err.value.beanie_hint
        == 'Write every stage as an object with one operator, for example {"$match": {"plan": "pro"}}.'
    )


async def test_plan_only_costs_the_query_without_running_it():
    log = CommandLog()
    async with scratch_database("query_plan", listeners=[log]) as database:
        await init_on(database, Order)
        await database["orders"].insert_many(
            [{"plan": "pro", "amount": 20}, {"plan": "free", "amount": 10}]
        )
        runner = make_runner(database)
        log.clear()
        planned = await runner.plan(
            {"collection": "orders", "pipeline": [{"$match": {"plan": "pro"}}]}
        )
        assert planned.page.documents == []
        assert planned.cost is not None
        assert planned.cost.scan == "collection"
        assert planned.cost.documents == 2
        assert "explain" in log.names
        assert "aggregate" not in log.names


async def test_javascript_is_always_refused(shop):
    with pytest.raises(PolicyError, match="JavaScript") as err:
        await make_runner(shop).run(
            {
                "collection": "orders",
                "pipeline": [{"$match": {"$where": "this.amount > 1"}}],
            }
        )
    assert (
        err.value.beanie_hint
        == "Use query operators or $expr with $gt, $and, $regexMatch and similar instead."
    )


async def test_write_stages_are_refused_in_every_mode(shop):
    query = {"collection": "orders", "pipeline": [{"$out": "copy"}]}
    for mode in (Mode.READ_ONLY, Mode.FULL):
        with pytest.raises(PolicyError, match=r"\$out") as refused:
            await make_runner(shop, mode=mode).run(query)
        assert (
            refused.value.beanie_hint
            == "Store a result with your application code; the "
            "change tool does not write the result of a pipeline."
        )
    assert "copy" not in await shop.list_collection_names()


async def test_denied_collections_cannot_be_joined(shop):
    with pytest.raises(PolicyError, match="customers") as err:
        await make_runner(
            shop, collections_deny=(Name("customers"), Prefix("system."))
        ).run(
            {
                "collection": "orders",
                "pipeline": [
                    {
                        "$lookup": {
                            "from": "customers",
                            "localField": "customer_id",
                            "foreignField": "_id",
                            "as": "customer",
                        }
                    }
                ],
            }
        )
    assert (
        err.value.beanie_hint
        == "List the collections to see which ones can be used."
    )


async def test_the_query_limit_applies(shop):
    result = await make_runner(shop).run({"collection": "orders", "limit": 2})
    assert len(result.page.documents) == 2
    assert result.page.truncated


async def test_the_server_version_is_asked_once():
    log = CommandLog()
    async with scratch_database("query_ver", listeners=[log]) as database:
        runner = QueryRunner(
            DataService(database, Policy(mode=Mode.READ_ONLY), models=MODELS)
        )
        log.clear()
        first = await runner.server_version()
        second = await runner.server_version()
        assert first == second
        assert first is not None
        assert log.names.count("buildInfo") == 1


async def test_a_given_version_is_never_asked():
    log = CommandLog()
    async with scratch_database(
        "query_ver_given", listeners=[log]
    ) as database:
        runner = QueryRunner(
            DataService(database, Policy(mode=Mode.READ_ONLY), models=MODELS),
            server_version=(8, 0, 0),
        )
        log.clear()
        assert await runner.server_version() == (8, 0, 0)
        assert "buildInfo" not in log.names


async def test_an_answer_without_a_cost_has_no_cost_in_its_dict(shop):
    runner = QueryRunner(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS),
        check_cost=False,
    )
    result = await runner.run({"collection": "orders", "pipeline": []})
    assert result.cost is None
    assert "cost" not in result.to_dict()
