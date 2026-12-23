"""`FieldRef._stored` caches the resolved positional path per reference so
repeated accesses of `matched()`, `each()`, and `where()` do not re-walk
the field plan."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.fields.reference import FieldHandle, FieldRef
from beanie._odm.utils.field_shapes import class_key
from beanie.fields import each, matched, where

pytestmark = pytest.mark.unit


class Card(BaseModel):
    number: int = 0


class Order(Document):
    cards: list[Card] = []


class CountingPlan:
    def __init__(self, real: Any) -> None:
        self._real = real
        self.resolves = 0

    def resolve(self, key: str, segments: Any) -> Any:
        self.resolves += 1
        return self._real.resolve(key, segments)


class CountingHandle(FieldHandle):
    def __init__(self) -> None:
        super().__init__()
        self.counter: CountingPlan | None = None

    @property
    def plan(self) -> Any:
        real = super().plan
        if self.counter is None or self.counter._real is not real:
            self.counter = CountingPlan(real)
        return self.counter


@pytest.mark.parametrize(
    "build, expected",
    [
        (lambda base: matched(base).number, "cards.$.number"),
        (lambda base: each(base).number, "cards.$[].number"),
        (lambda base: where(base, "c").number, "cards.$[c].number"),
    ],
    ids=["matched", "each", "where"],
)
def test_positional_field_ref_computes_stored_path_once(
    build: Any, expected: str
) -> None:
    handle = CountingHandle()
    handle.register(Order)
    base: FieldRef[Any] = FieldRef(
        handle, class_key(Order), (("attr", "cards"),), "Order"
    )
    target = build(base)
    assert handle.counter is not None
    handle.counter.resolves = 0

    first = str(target)
    resolves_after_first = handle.counter.resolves
    second = str(target)
    resolves_after_second = handle.counter.resolves

    assert first == expected
    assert second == expected
    assert resolves_after_first >= 1
    assert resolves_after_second == resolves_after_first
