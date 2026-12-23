"""Scenario tests for the 'Code instead of a pipeline' flow on admin-data.md."""

import pytest

from beanie import Document
from beanie.exceptions import CodeError, PolicyError
from beanie.platform.access import Name
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code
from beanie.platform.explore._python_text import to_python
from tests.support.database import init, init_on, scratch_database

pytestmark = pytest.mark.scenario

DOCS_CODE = (
    'frame("orders")'
    '.filter(col("amount") > 10)'
    '.group_by("plan")'
    '.agg(revenue=Sum("amount"))'
    '.sort("-revenue")'
)


class Order(Document):
    status: str = ""
    plan: str = ""
    amount: int = 0

    class Settings:
        name = "orders"


async def test_docs_frame_code_runs_end_to_end_and_round_trips_to_python():
    query = read_code(DOCS_CODE)
    assert query.collection == "orders"

    async with scratch_database("code_scen") as database:
        await init_on(database, Order)
        await database["orders"].insert_many(
            [
                {"plan": "free", "amount": 5},
                {"plan": "free", "amount": 25},
                {"plan": "pro", "amount": 40},
                {"plan": "pro", "amount": 60},
                {"plan": "team", "amount": 50},
            ]
        )
        runner = QueryRunner(
            DataService(database, Policy(), models={"orders": Order})
        )
        result = await runner.run(query.stored())

    assert result.page.documents == [
        {"plan": "pro", "revenue": 100},
        {"plan": "team", "revenue": 50},
        {"plan": "free", "revenue": 25},
    ]
    assert result.exact is True
    assert result.cost is not None
    assert result.cost.scan == "collection"
    assert result.cost.documents == 5

    rendered = to_python(result.query)
    assert read_code(rendered).pipeline == result.query.pipeline


async def test_docs_model_find_code_runs_end_to_end():
    async with init(Order) as env:
        await Order.insert_many(
            [
                Order(status="paid", plan="pro", amount=80),
                Order(status="draft", plan="pro", amount=200),
                Order(status="paid", plan="free", amount=30),
            ]
        )
        query = read_code(
            'Order.find(Order.status == "paid").frame().sort("-amount")',
            models={"Order": Order},
        )
        runner = QueryRunner(
            DataService(env.database, Policy(), models={"orders": Order})
        )
        result = await runner.run(query.stored())

    assert [(doc["plan"], doc["amount"]) for doc in result.page.documents] == [
        ("pro", 80),
        ("free", 30),
    ]


async def test_docs_code_still_enforces_sandbox_and_policy_gates():
    with pytest.raises(
        CodeError, match="cannot be read: invalid syntax"
    ) as import_err:
        read_code("import os")
    assert (
        import_err.value.beanie_hint
        == "Fix the line and column named in the message: the code must be one valid Python expression."
    )

    with pytest.raises(
        CodeError, match="the call 'raw_stage' is not allowed"
    ) as raw_err:
        read_code('frame("orders").raw_stage({"$match": {}})')
    assert raw_err.value.beanie_hint.startswith("Calls here:")
    assert "filter" in raw_err.value.beanie_hint

    query = read_code(DOCS_CODE)
    async with scratch_database("code_deny") as database:
        await init_on(database, Order)
        await database["orders"].insert_one({"plan": "pro", "amount": 50})
        runner = QueryRunner(
            DataService(
                database,
                Policy(collections_deny=(Name("orders"),)),
                models={"orders": Order},
            )
        )
        with pytest.raises(
            PolicyError, match="collection 'orders' is not available"
        ) as denied:
            await runner.run(query.stored())
        assert (
            denied.value.beanie_hint
            == "List the collections to see which ones can be used."
        )
