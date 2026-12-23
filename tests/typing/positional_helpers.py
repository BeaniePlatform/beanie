"""Typing check for `matched()`, `each()` and `where()`: a list field gives a
`FieldRef` of its element type in pyright (the plain `list[T]`) and in mypy.
Nothing executes."""

from typing import assert_type

from pydantic import BaseModel

from beanie import Document
from beanie.fields import FieldRef, each, matched, where


class LinePart(BaseModel):
    qty: int


class Basket(Document):
    lines: list[LinePart]


def check_helpers_type_the_element() -> None:
    assert_type(matched(Basket.lines), FieldRef[LinePart])
    assert_type(each(Basket.lines), FieldRef[LinePart])
    assert_type(where(Basket.lines, "c"), FieldRef[LinePart])
