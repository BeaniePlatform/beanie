"""Negative, error, and recovery scenarios for Frame: build-time validation,
value() cardinality errors, drifted schema recovery, and server OperationFailure
wrapping (FC-38, FC-40, FC-44, FC-62)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError
from pymongo.errors import OperationFailure

from beanie import Document, agg
from beanie.exceptions import (
    BeanieError,
    ExternalError,
    QueryError,
    StoredDataError,
)
from tests.support.database import init

pytestmark = pytest.mark.scenario


class SaleOrder(Document):
    status: str
    total: float


class Refund(Document):
    amount: float


class CatalogItem(Document):
    name: str
    price: float


class Ledger(Document):
    code: str
    amount: float


class StrictLedgerProjection(BaseModel):
    code: str
    amount: float


async def test_invalid_frame_steps_raise_query_error_with_hint_at_build_time():
    """FC-38: Typo, wrong model, same-step read, plain text matching field, missing sort."""
    async with init(SaleOrder, Refund):
        with pytest.raises(QueryError, match="status") as err_typo:
            SaleOrder.find().frame().group_by("statuss")
        assert err_typo.value.beanie_hint

        with pytest.raises(QueryError) as err_owner:
            SaleOrder.find().frame().select(Refund.amount)
        assert err_owner.value.beanie_hint

        with pytest.raises(QueryError) as err_same_step:
            SaleOrder.find().frame().with_columns(
                a=agg.Col("total"), b=agg.Upper("a")
            )
        assert err_same_step.value.beanie_hint

        with pytest.raises(QueryError) as err_plain_text:
            SaleOrder.find().frame().with_columns(label="status")
        assert err_plain_text.value.beanie_hint

        with pytest.raises(QueryError) as err_missing_sort:
            agg.Sum(SaleOrder.total).over(window="running")
        assert err_missing_sort.value.beanie_hint


async def test_value_cardinality_and_column_count_errors_have_hints():
    """FC-40: value() with >1 row, 0 rows, and >1 column raises QueryError with hint."""
    async with init(CatalogItem):
        await CatalogItem(name="Ham", price=5.0).insert()
        await CatalogItem(name="Milk", price=2.0).insert()
        await CatalogItem(name="Bread", price=3.0).insert()

        with pytest.raises(
            QueryError, match="one row, got more than one"
        ) as err_many:
            await CatalogItem.find().frame().select("price").value()
        assert err_many.value.beanie_hint

        with pytest.raises(QueryError, match="one row, got none") as err_none:
            await (
                CatalogItem.find()
                .frame()
                .filter(CatalogItem.price > 99)
                .select("price")
                .value()
            )
        assert err_none.value.beanie_hint

        with pytest.raises(QueryError, match="one column") as err_cols:
            await (
                CatalogItem.find()
                .frame()
                .filter(CatalogItem.name == "Ham")
                .select("price", "name")
                .value()
            )
        assert err_cols.value.beanie_hint


async def test_drifted_rows_dict_read_projection_error_and_type_recovery():
    """FC-44: Drifted raw rows -> dict Frame succeeds, projection raises ValidationError, agg.Type recovers."""
    async with init(Ledger):
        await Ledger(code="ok", amount=12.5).insert()
        await Ledger.get_pymongo_collection().insert_many(
            [
                {"code": "bad", "amount": "not-a-number"},
                {"code": "missing_amount"},
            ]
        )

        raw_rows = await Ledger.find().frame().sort("code").to_list()
        assert [r["code"] for r in raw_rows] == ["bad", "missing_amount", "ok"]

        with pytest.raises(StoredDataError) as err_stored:
            await (
                Ledger.find()
                .frame(projection_model=StrictLedgerProjection)
                .to_list()
            )
        assert isinstance(err_stored.value.__cause__, ValidationError)
        assert err_stored.value.beanie_hint

        clean_rows = (
            await Ledger.find()
            .frame()
            .filter(agg.Type("amount") == "double")
            .select("code", "amount")
            .to_list()
        )
        assert [(r["code"], r["amount"]) for r in clean_rows] == [("ok", 12.5)]


async def test_server_divide_by_zero_wraps_operation_failure_with_cause_and_hint():
    """FC-62: Server $divide by 0 in to_list() and explain() wraps OperationFailure."""
    async with init(SaleOrder):
        await SaleOrder(status="paid", total=10.0).insert()

        bad_frame = (
            SaleOrder.find()
            .frame()
            .with_columns(bad=agg.Op("$divide", SaleOrder.total, 0))
        )

        with pytest.raises(ExternalError) as err_list:
            await bad_frame.to_list()
        assert type(err_list.value).__name__ == "OperationFailureDriverError"
        assert isinstance(err_list.value, BeanieError)
        assert isinstance(err_list.value, OperationFailure)
        assert isinstance(err_list.value.__cause__, OperationFailure)
        assert err_list.value.beanie_hint

        with pytest.raises(ExternalError) as err_explain:
            await bad_frame.explain(verbosity="executionStats")
        assert (
            type(err_explain.value).__name__ == "OperationFailureDriverError"
        )
        assert isinstance(err_explain.value, BeanieError)
        assert isinstance(err_explain.value, OperationFailure)
        assert isinstance(err_explain.value.__cause__, OperationFailure)
        assert err_explain.value.beanie_hint
