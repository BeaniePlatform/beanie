"""
Typing check for the rows of a Frame. Run by `pyright` and `mypy`; nothing
executes.

`frame(projection_model=Row)` is a `Frame[Row]`, so `to_list()` is a list of
`Row` and a field of a row has its own type. Without a projection model the
rows are not typed.
"""

from typing import Any, assert_type

from pydantic import BaseModel

from beanie import Document, agg


class Product(Document):
    category: str
    price: float


class CategoryTotalProjection(BaseModel):
    category: str
    total: float


async def typed_rows() -> None:
    rows = await (
        Product.find()
        .frame(projection_model=CategoryTotalProjection)
        .group_by(Product.category)
        .agg(total=agg.Sum(Product.price))
        .sort("category")
        .to_list()
    )
    assert_type(rows, list[CategoryTotalProjection])
    assert_type(rows[0].total, float)
    assert_type(rows[0].category, str)


async def untyped_rows() -> None:
    rows = await Product.find().frame().to_list()
    assert_type(rows, list[Any])
