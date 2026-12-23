"""Feature tests for built-in recipes running through QueryRunner on a real
MongoDB collection, and server-version checks for MongoDB 7.0+ operators."""

import datetime as dt
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import MalformedQueryError
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.explore._recipes import builtin_recipes
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Person(Document):
    name: str = ""
    age: Any = None
    email: str | None = None
    plan: str = ""
    joined: dt.datetime | None = None

    class Settings:
        name = "people"


class Score(Document):
    amount: int = 0

    class Settings:
        name = "scores"


class Order(Document):
    status: str = ""
    amount: int = 0

    class Settings:
        name = "orders"


MODELS = {"people": Person, "scores": Score, "orders": Order}


@pytest.fixture
async def people():
    async with scratch_database("recipes") as database:
        await init_on(database, Person, Score, Order)
        await database["people"].insert_many(
            [
                {
                    "name": "alice",
                    "age": 10,
                    "email": "alice@example.com",
                    "plan": "pro",
                    "joined": dt.datetime(2024, 1, 3),
                },
                {
                    "name": "bob",
                    "age": 20,
                    "email": None,
                    "plan": "pro",
                    "joined": dt.datetime(2024, 1, 20),
                },
                {
                    "name": "cara",
                    "age": 30,
                    "plan": "free",
                    "joined": dt.datetime(2024, 2, 1),
                },
                {
                    "name": "cara",
                    "age": 40,
                    "email": "cara@example.com",
                    "plan": "free",
                    "joined": dt.datetime(2024, 3, 9),
                },
                {
                    "name": "dan",
                    "age": "unknown",
                    "email": "dan@example.com",
                    "plan": "team",
                    "joined": dt.datetime(2024, 3, 10),
                },
            ]
        )
        yield QueryRunner(DataService(database, Policy(), models=MODELS))


@pytest.fixture
async def database():
    async with scratch_database("recipes_ver") as db:
        await init_on(db, Person, Score, Order)
        yield db


async def run(runner: QueryRunner, name: str, **args):
    query = builtin_recipes().expand(name, {"collection": "people", **args})
    return (await runner.run(query)).page.documents


async def test_top_values(people: QueryRunner):
    rows = await run(people, "top_values", field="plan")
    assert {row["value"]: row["count"] for row in rows} == {
        "pro": 2,
        "free": 2,
        "team": 1,
    }


async def test_missing_rate_counts_null_and_absent(people: QueryRunner):
    (row,) = await run(people, "missing_rate", field="email")
    assert (row["total"], row["missing"]) == (5, 2)
    assert row["missing_rate"] == pytest.approx(0.4)


async def test_numeric_summary(people: QueryRunner):
    await people.service.database["scores"].insert_many(
        [{"amount": 1}, {"amount": 2}, {"amount": 3}]
    )
    query = builtin_recipes().expand(
        "numeric_summary", {"collection": "scores", "field": "amount"}
    )
    (row,) = (await people.run(query)).page.documents
    assert (row["n"], row["min"], row["max"], row["avg"]) == (3, 1, 3, 2)


async def test_duplicates(people: QueryRunner):
    rows = await run(people, "duplicates", field="name")
    assert rows == [{"value": "cara", "count": 2}]


async def test_per_period(people: QueryRunner):
    rows = await run(people, "per_period", field="joined")
    assert [row["count"] for row in rows] == [2, 1, 2]
    assert rows[0]["period"] == dt.datetime(2024, 1, 1)


async def test_type_mix(people: QueryRunner):
    rows = await run(people, "type_mix", field="age")
    assert {row["type"]: row["count"] for row in rows} == {
        "int": 4,
        "string": 1,
    }


async def test_distinct_count(people: QueryRunner):
    (row,) = await run(people, "distinct_count", field="plan")
    assert row["distinct"] == 3


async def test_recent_and_sample(people: QueryRunner):
    rows = await run(people, "recent", field="joined", n=2)
    assert [row["name"] for row in rows] == ["dan", "cara"]
    assert len(await run(people, "sample_docs", n=3)) == 3


async def test_histogram(people: QueryRunner):
    rows = await run(people, "histogram", field="joined", buckets=2)
    assert 1 <= len(rows) <= 2
    assert sum(row["count"] for row in rows) == 5
    for row in rows:
        assert set(row) == {"bucket_min", "bucket_max", "count"}


async def test_percentiles_recipe_is_refused_on_a_server_below_seven(database):
    runner = QueryRunner(
        DataService(database, models=MODELS),
        server_version=(6, 0, 11),
    )
    recipes = builtin_recipes()
    query = recipes.expand("percentiles", recipes.get("percentiles").example)
    with pytest.raises(
        MalformedQueryError, match=r"\$median.*7\.0.*6\.0\.11"
    ) as median_err:
        await runner.run(query)
    assert "MongoDB 7.0" in median_err.value.beanie_hint
    with pytest.raises(
        MalformedQueryError, match=r"\$percentile"
    ) as percentile_err:
        await runner.run(
            {
                "collection": "orders",
                "pipeline": [
                    {
                        "$group": {
                            "_id": None,
                            "quantiles": {
                                "$percentile": {
                                    "input": "$amount",
                                    "p": [0.5],
                                    "method": "approximate",
                                }
                            },
                        }
                    }
                ],
            }
        )
    assert "MongoDB 7.0" in percentile_err.value.beanie_hint


async def test_a_pipeline_without_seven_operators_is_not_refused(database):
    await database["orders"].insert_one({"status": "paid"})
    runner = QueryRunner(
        DataService(database, models=MODELS),
        server_version=(6, 0, 11),
        check_cost=False,
    )
    result = await runner.run(
        {"collection": "orders", "pipeline": [{"$count": "total"}]}
    )
    assert result.page.documents == [{"total": 1}]
