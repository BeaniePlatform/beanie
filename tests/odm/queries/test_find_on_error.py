"""`on_error` on `find()` / `FindMany`: `OnError.STRICT` (default) raises on
broken stored rows as before, while `OnError.COLLECT` returns a frozen
`ReadResult(documents, errors)` with `RowError(id, error, hint)` entries
pointing to `.raw()`."""

from dataclasses import FrozenInstanceError, is_dataclass
from enum import StrEnum
from typing import Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, ValidationError, model_validator

from beanie import Document
from beanie.exceptions import StoredDataError
from beanie.queries import OnError, ReadResult, RowError
from tests.support.database import init

pytestmark = pytest.mark.feature


class OrderSummaryProjection(BaseModel):
    code: str
    amount: int


class Order(Document):
    code: str
    amount: int


class FaultyOrder(Document):
    code: str

    @model_validator(mode="after")
    def _reject_sentinel(self) -> "FaultyOrder":
        if self.code == "FAIL_NON_VALIDATION":
            raise StoredDataError("corrupt payload", hint="check key")
        return self


@pytest.fixture
async def database():
    async with init(Order, FaultyOrder) as database:
        yield database


def test_on_error_is_a_str_enum_with_strict_and_collect():
    assert issubclass(OnError, StrEnum)
    assert OnError.STRICT.value == "strict"
    assert OnError.COLLECT.value == "collect"


async def test_strict_is_default_and_raises_across_to_list_await_and_aiter(
    database,
):
    await Order(code="A-1", amount=10).insert()
    await Order.get_pymongo_collection().insert_one(
        {"code": "BAD", "amount": "not-an-int"}
    )

    with pytest.raises(StoredDataError) as default_caught:
        await Order.find().to_list()
    assert isinstance(default_caught.value.__cause__, ValidationError)

    with pytest.raises(StoredDataError) as explicit_caught:
        await Order.find(on_error=OnError.STRICT).to_list()
    assert isinstance(explicit_caught.value.__cause__, ValidationError)

    with pytest.raises(StoredDataError) as awaited_caught:
        await Order.find(on_error=OnError.STRICT)
    assert isinstance(awaited_caught.value.__cause__, ValidationError)

    with pytest.raises(StoredDataError) as aiter_caught:
        async for _ in Order.find(on_error=OnError.STRICT):
            pass
    assert isinstance(aiter_caught.value.__cause__, ValidationError)


async def test_collect_separates_valid_documents_and_row_errors_with_raw_hint(
    database,
):
    valid_a = await Order(code="A-1", amount=10).insert()
    valid_b = await Order(code="B-2", amount=20).insert()
    bad_id_1 = ObjectId()
    bad_id_2 = ObjectId()
    await Order.get_pymongo_collection().insert_many(
        [
            {"_id": bad_id_1, "code": "C-3", "amount": "oops"},
            {"_id": bad_id_2, "amount": 50},  # missing required `code`
        ]
    )

    result = await Order.find(on_error=OnError.COLLECT).sort("code").to_list()

    assert isinstance(result, ReadResult)
    assert is_dataclass(result)
    assert [type(doc) for doc in result.documents] == [Order, Order]
    assert [(doc.id, doc.code, doc.amount) for doc in result.documents] == [
        (valid_a.id, "A-1", 10),
        (valid_b.id, "B-2", 20),
    ]
    assert len(result.errors) == 2
    by_id = {err.id: err for err in result.errors}
    assert set(by_id) == {bad_id_1, bad_id_2}
    for row_id, row_err in by_id.items():
        assert isinstance(row_err, RowError)
        assert is_dataclass(row_err)
        assert row_err.id == row_id
        assert isinstance(row_err.error, ValidationError)
        assert ".raw()" in row_err.hint
        assert "Order" in row_err.hint

    # Verify frozen dataclasses cannot be mutated
    frozen_result: Any = result
    with pytest.raises(FrozenInstanceError):
        frozen_result.documents = []
    frozen_row_err: Any = result.errors[0]
    with pytest.raises(FrozenInstanceError):
        frozen_row_err.hint = "changed"

    # End-to-end: inspect broken row via .raw() using RowError.id
    raw_broken = await Order.find_one({"_id": bad_id_1}).raw()
    assert raw_broken == {"_id": bad_id_1, "code": "C-3", "amount": "oops"}


async def test_collect_works_with_find_many_find_all_await_and_chaining(
    database,
):
    # Empty collection -> empty ReadResult
    empty = await Order.find(on_error=OnError.COLLECT)
    assert empty == ReadResult(documents=[], errors=[])

    # All valid rows via find_all and find_many
    await Order.insert_many(
        [Order(code="X-1", amount=1), Order(code="X-2", amount=2)]
    )
    all_good = await Order.find_all(on_error=OnError.COLLECT).sort("code")
    assert [type(doc) for doc in all_good.documents] == [Order, Order]
    assert [doc.code for doc in all_good.documents] == ["X-1", "X-2"]
    assert all_good.errors == []

    many_good = await Order.find_many(
        Order.amount >= 2, on_error=OnError.COLLECT
    ).to_list()
    assert isinstance(many_good, ReadResult)
    assert [type(doc) for doc in many_good.documents] == [Order]
    assert [doc.code for doc in many_good.documents] == ["X-2"]
    assert many_good.errors == []

    # Chaining preserves on_error and allows overriding back to STRICT
    bad_id = ObjectId()
    await Order.get_pymongo_collection().insert_one(
        {"_id": bad_id, "code": "X-3", "amount": "bad"}
    )
    chained = (
        await Order.find(on_error=OnError.COLLECT)
        .find(Order.code != "X-1")
        .sort("code")
        .to_list()
    )
    assert [type(doc) for doc in chained.documents] == [Order]
    assert [doc.code for doc in chained.documents] == ["X-2"]
    assert [err.id for err in chained.errors] == [bad_id]

    with pytest.raises(StoredDataError):
        await (
            Order.find(on_error=OnError.COLLECT)
            .find(on_error=OnError.STRICT)
            .to_list()
        )


async def test_collect_works_with_projection_model_on_mixed_and_all_broken_rows(
    database,
):
    await Order(code="P-0", amount=42).insert()
    bad_id = ObjectId()
    await Order.get_pymongo_collection().insert_one(
        {"_id": bad_id, "code": "P-1", "amount": "invalid"}
    )

    mixed = (
        await Order.find(
            projection_model=OrderSummaryProjection,
            on_error=OnError.COLLECT,
        )
        .sort("code")
        .to_list()
    )
    assert [type(doc) for doc in mixed.documents] == [OrderSummaryProjection]
    assert [(doc.code, doc.amount) for doc in mixed.documents] == [("P-0", 42)]
    assert len(mixed.errors) == 1
    assert mixed.errors[0].id == bad_id
    assert isinstance(mixed.errors[0].error, ValidationError)
    assert ".raw()" in mixed.errors[0].hint

    all_broken = await Order.find(
        Order.code == "P-1",
        projection_model=OrderSummaryProjection,
        on_error=OnError.COLLECT,
    ).to_list()
    assert all_broken.documents == []
    assert [err.id for err in all_broken.errors] == [bad_id]

    all_proj = await Order.find_all(
        projection_model=OrderSummaryProjection, on_error=OnError.COLLECT
    ).to_list()
    assert [type(doc) for doc in all_proj.documents] == [
        OrderSummaryProjection
    ]
    assert [err.id for err in all_proj.errors] == [bad_id]


async def test_collect_reraises_non_validation_stored_data_error(database):
    await FaultyOrder.get_pymongo_collection().insert_one(
        {"code": "FAIL_NON_VALIDATION"}
    )
    with pytest.raises(StoredDataError, match="corrupt payload"):
        await FaultyOrder.find(on_error=OnError.COLLECT).to_list()
