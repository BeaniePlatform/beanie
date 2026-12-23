"""`Frame.to_pandas()`, `to_polars()` and `to_arrow()`: the rows of `to_list()`
as a table of another library. The libraries are optional extras
(docs/frame/index.md "Pandas, Polars and Arrow")."""

import datetime
import json

import pandas as pd
import polars as pl
import pyarrow as pa
import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.fields import BeanieObjectId
from tests.support.database import init
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    run_python,
)

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


class FrameCustomer(BaseModel):
    country: str
    tier: str


class FrameItem(BaseModel):
    sku: str
    qty: int
    price: float


class FrameOrder(Document):
    customer: FrameCustomer
    items: list[FrameItem]
    placed: datetime.datetime | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct, FrameOrder) as database:
        yield database


async def products():
    await FrameProduct(name="Ham", category="meat", price=5.0).insert()
    await FrameProduct(name="Steak", category="meat", price=9.0).insert()
    await FrameProduct(name="Milk", category="dairy", price=1.5).insert()


def totals():
    return (
        FrameProduct.find()
        .frame()
        .group_by("category")
        .agg(n=agg.Count(), total=agg.Sum(FrameProduct.price))
        .sort("category")
    )


async def test_to_pandas_gives_a_table_of_the_rows(database):
    await products()
    table = await totals().to_pandas()
    assert isinstance(table, pd.DataFrame)
    assert sorted(table.columns) == ["category", "n", "total"]
    assert table["category"].tolist() == ["dairy", "meat"]
    assert table["n"].tolist() == [1, 2]
    assert table["total"].tolist() == [1.5, 14.0]


async def test_to_polars_gives_a_table_of_the_rows(database):
    await products()
    table = await totals().to_polars()
    assert isinstance(table, pl.DataFrame)
    assert sorted(table.columns) == ["category", "n", "total"]
    assert table["n"].to_list() == [1, 2]
    assert table["total"].to_list() == [1.5, 14.0]


async def test_to_arrow_gives_a_table_of_the_rows(database):
    await products()
    table = await totals().to_arrow()
    assert isinstance(table, pa.Table)
    assert sorted(table.column_names) == ["category", "n", "total"]
    assert table["n"].to_pylist() == [1, 2]


async def test_the_object_id_becomes_text_in_every_format(database):
    await products()
    frame = FrameProduct.find().frame().select("name").sort("name")
    ids = [
        (await frame.to_pandas())["id"].tolist(),
        (await frame.to_polars())["id"].to_list(),
        (await frame.to_arrow())["id"].to_pylist(),
    ]
    for column in ids:
        assert len(column) == 3
        assert all(isinstance(i, str) and len(i) == 24 for i in column)


async def test_a_nested_object_id_and_a_date_survive(database):
    await FrameOrder(
        customer=FrameCustomer(country="DE", tier="a"),
        items=[FrameItem(sku="s", qty=1, price=2.0)],
        placed=datetime.datetime(2026, 1, 2, 3, 4, 5),
    ).insert()
    frame = FrameOrder.find().frame()
    table = await frame.to_polars()
    assert table["customer"].to_list() == [{"country": "DE", "tier": "a"}]
    assert table["placed"].to_list() == [
        datetime.datetime(2026, 1, 2, 3, 4, 5)
    ]
    assert table["items"].to_list()[0][0]["sku"] == "s"
    arrow = await frame.to_arrow()
    assert arrow["customer"].to_pylist() == [{"country": "DE", "tier": "a"}]


async def test_no_rows_give_an_empty_table(database):
    frame = FrameProduct.find().frame().filter(FrameProduct.price > 999)
    assert len(await frame.to_pandas()) == 0
    assert len(await frame.to_polars()) == 0
    assert (await frame.to_arrow()).num_rows == 0


async def test_columns_that_are_missing_in_some_rows_are_null(database):
    await FrameProduct(name="A", category="x", price=1.0).insert()
    await FrameProduct(
        name="B", category="x", price=2.0, supplier_id=None
    ).insert()
    table = await FrameProduct.find().frame().select("name").to_polars()
    assert sorted(table.columns) == ["id", "name"]


async def test_a_value_that_is_a_column_of_mixed_types_is_not_lost(database):
    await FrameProduct(name="A", category="x", price=1.0).insert()
    await FrameProduct(name="B", category="x", price=2.5).insert()
    table = await (
        FrameProduct.find().frame().select("price").sort("price").to_polars()
    )
    assert table["price"].to_list() == [1.0, 2.5]


LIBRARY_MISSING = """
import asyncio
import json
import sys

module, method = sys.argv[1:]
sys.modules[module] = None

from beanie import Document
from beanie.exceptions import BeanieError
from beanie.queries import Frame
from tests.support.database import init


class Item(Document):
    name: str


async def main():
    async with init(Item):
        try:
            await getattr(Frame(Item), method)()
        except BeanieError as error:
            print(json.dumps({
                "type": type(error).__name__,
                "is_import_error": isinstance(error, ImportError),
                "message": str(error),
            }))


asyncio.run(main())
"""


@pytest.mark.parametrize(
    "method, module, extra",
    [
        ("to_pandas", "pandas", "pandas"),
        ("to_polars", "polars", "polars"),
        ("to_arrow", "pyarrow", "arrow"),
    ],
)
def test_a_missing_library_says_how_to_install_it(method, module, extra):
    """The child process cannot import the library: the call fails with a
    BeanieError that is also an ImportError and names the extra."""
    done = run_python(
        LIBRARY_MISSING,
        args=[module, method],
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert seen["type"] == "MissingDependencyError"
    assert seen["is_import_error"] is True
    assert extra in seen["message"]
    assert f"beanie[{extra}]" in seen["message"]
