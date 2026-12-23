"""`value()` gives the one value of a one-row, one-column Frame, and `explain()`
gives the plan of the pipeline (docs/frame/index.md "One value", "Explain")."""

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct) as database:
        yield database


async def products():
    await FrameProduct(name="Ham", category="meat", price=5.0).insert()
    await FrameProduct(name="Steak", category="meat", price=9.0).insert()
    await FrameProduct(name="Milk", category="dairy", price=1.5).insert()


def frame():
    return FrameProduct.find().frame()


async def test_value_gives_the_count(database):
    await products()
    assert await frame().count().value() == 3
    assert await frame().count("n").value() == 3


async def test_value_of_a_count_with_no_rows_is_zero(database):
    assert await frame().count().value() == 0


async def test_value_gives_the_sum(database):
    await products()
    total = await frame().group_by().agg(t=agg.Sum(FrameProduct.price)).value()
    assert total == pytest.approx(15.5)


async def test_value_of_one_field_ignores_the_id(database):
    await products()
    one = frame().filter(FrameProduct.name == "Ham").select("price")
    assert await one.value() == pytest.approx(5.0)


async def test_value_reads_a_model_result(database):
    await products()

    class Total(BaseModel):
        total: float

    got = await (
        FrameProduct.find()
        .frame(projection_model=Total)
        .group_by()
        .agg(total=agg.Sum(FrameProduct.price))
        .value()
    )
    assert got == pytest.approx(15.5)


async def test_value_needs_one_row(database):
    await products()
    with pytest.raises(QueryError, match="one row, got more than one"):
        await frame().select("price").value()
    with pytest.raises(QueryError, match="one row, got none"):
        await frame().filter(FrameProduct.price > 99).select("price").value()


async def test_value_needs_one_column(database):
    await products()
    two = frame().filter(FrameProduct.name == "Ham").select("price", "name")
    with pytest.raises(QueryError, match=r"one column.*name.*price"):
        await two.value()


async def test_explain_returns_the_plan(database):
    await products()
    plan = await frame().filter(FrameProduct.price > 1).explain()
    assert isinstance(plan, dict)
    text = str(plan)
    assert FrameProduct.beanie_model.collection_name in text
    assert "price" in text


async def test_explain_gives_the_plan_of_a_group(database):
    await products()
    plan = await frame().group_by("category").agg(n=agg.Count()).explain()
    assert "$group" in str(plan)


async def test_explain_takes_a_verbosity(database):
    await products()
    plan = await frame().explain(verbosity="executionStats")
    assert "executionStats" in str(plan)


async def test_explain_refuses_an_unknown_verbosity(database):
    with pytest.raises(QueryError, match="verbosity"):
        await frame().explain(verbosity="loud")
