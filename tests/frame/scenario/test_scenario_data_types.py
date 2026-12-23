"""Data and type matrix scenarios for Frame and Charts: non-ObjectId _id,
Decimal/Decimal128, stdlib/Enum/nested types, Optional/keep_nulls,
state/revision settings, and field aliases/exclude (FC-13, FC-15, FC-19,
FC-21, FC-24, FC-29)."""

from __future__ import annotations

from decimal import Decimal
from enum import IntEnum, StrEnum
from uuid import UUID, uuid4

import pandas as pd
import polars as pl
import pyarrow as pa
import pytest
from bson import Binary, Decimal128
from pydantic import BaseModel, Field

from beanie import Document, agg, charts
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.scenario


class UuidItem(Document):
    id: UUID = Field(default_factory=uuid4)
    val: int


class UuidTag(Document):
    id: UUID = Field(default_factory=uuid4)
    label: str


class IntItem(Document):
    id: int
    val: int


class IntTag(Document):
    id: int
    label: str


class StrItem(Document):
    id: str
    val: int


class StrTag(Document):
    id: str
    label: str


class Invoice(Document):
    currency: str
    amount: Decimal


class JobStatus(StrEnum):
    OPEN = "open"
    DONE = "done"


class JobPriority(IntEnum):
    LOW = 1
    HIGH = 2


class OwnerPart(BaseModel):
    name: str


class Job(Document):
    correlation_id: UUID
    status: JobStatus
    priority: JobPriority
    active: bool
    tags: list[str]
    meta: dict[str, int]
    owner: OwnerPart


class OptKeep(Document):
    name: str
    val: float | None = None

    class Settings:
        keep_nulls = True


class OptDrop(Document):
    name: str
    val: float | None = None

    class Settings:
        keep_nulls = False


class PlainDoc(Document):
    x: int


class TrackedDoc(Document):
    x: int

    class Settings:
        use_state_management = True


class RevDoc(Document):
    x: int

    class Settings:
        use_revision = True


class AliasedRecord(Document):
    full_name: str = Field(alias="fullName")
    secret_note: str = Field(default="x", exclude=True)


async def test_non_objectid_ids_round_trip_export_join_and_chart():
    """FC-13: UUID, int, and str _id models in Frame, exports, join, and bar chart."""
    async with init(UuidItem, UuidTag, IntItem, IntTag, StrItem, StrTag):
        u1 = UUID("00000000-0000-4000-8000-000000000001")
        u2 = UUID("00000000-0000-4000-8000-000000000002")
        await UuidItem(id=u1, val=10).insert()
        await UuidItem(id=u2, val=20).insert()
        await UuidTag(id=u1, label="first").insert()
        await UuidTag(id=u2, label="second").insert()

        await IntItem(id=1, val=10).insert()
        await IntItem(id=2, val=20).insert()
        await IntTag(id=1, label="first").insert()
        await IntTag(id=2, label="second").insert()

        await StrItem(id="k1", val=10).insert()
        await StrItem(id="k2", val=20).insert()
        await StrTag(id="k1", label="first").insert()
        await StrTag(id="k2", label="second").insert()

        cases = [
            (UuidItem, UuidTag, [Binary.from_uuid(u1), Binary.from_uuid(u2)]),
            (IntItem, IntTag, [1, 2]),
            (StrItem, StrTag, ["k1", "k2"]),
        ]
        for model, tag_model, expected_ids in cases:
            frame = Frame(model).sort("_id")
            rows = await frame.to_list()
            assert [r["_id"] for r in rows] == expected_ids
            assert [r["val"] for r in rows] == [10, 20]

            pdf = await frame.to_pandas()
            assert isinstance(pdf, pd.DataFrame)
            assert "id" in pdf.columns
            assert pdf["val"].tolist() == [10, 20]

            pldf = await frame.to_polars()
            assert isinstance(pldf, pl.DataFrame)
            assert "id" in pldf.columns
            assert pldf["val"].to_list() == [10, 20]

            arrow_tbl = await frame.to_arrow()
            assert isinstance(arrow_tbl, pa.Table)
            assert "id" in arrow_tbl.column_names
            assert arrow_tbl["val"].to_pylist() == [10, 20]

            joined = (
                await Frame(model)
                .join(tag_model, left_on="_id", right_on="_id", as_="tag")
                .sort("_id")
                .to_list()
            )
            assert [r["tag"]["label"] for r in joined] == ["first", "second"]

            chart = charts.bar(rows, x="_id", y="val")
            assert "<svg" in chart.svg()
            assert '<figure class="bc"' in chart.html()


async def test_decimal_invoice_sum_exports_and_chart_parity():
    """FC-15: Decimal -> Decimal128 sum, pandas/polars/arrow exports, identical chart."""
    async with init(Invoice):
        await Invoice(currency="USD", amount=Decimal("12.34")).insert()
        await Invoice(currency="USD", amount=Decimal("87.66")).insert()
        await Invoice(currency="EUR", amount=Decimal("50.00")).insert()

        frame = (
            Invoice.find()
            .frame()
            .group_by("currency")
            .agg(total=agg.Sum(Invoice.amount))
            .sort("currency")
        )
        rows = await frame.to_list()
        assert rows == [
            {"currency": "EUR", "total": Decimal128("50.00")},
            {"currency": "USD", "total": Decimal128("100.00")},
        ]

        pdf = await frame.to_pandas()
        assert pdf["total"].tolist() == [Decimal("50.00"), Decimal("100.00")]

        pldf = await frame.to_polars()
        assert pldf["total"].to_list() == [Decimal("50.00"), Decimal("100.00")]

        arrow_tbl = await frame.to_arrow()
        assert arrow_tbl["total"].to_pylist() == [
            Decimal("50.00"),
            Decimal("100.00"),
        ]

        expected_html = charts.bar(rows, x="currency", y="total").html(
            id="inv"
        )
        assert (
            charts.bar(pdf, x="currency", y="total").html(id="inv")
            == expected_html
        )
        assert (
            charts.bar(pldf, x="currency", y="total").html(id="inv")
            == expected_html
        )
        assert (
            charts.bar(arrow_tbl, x="currency", y="total").html(id="inv")
            == expected_html
        )


async def test_stdlib_enums_and_nested_types_in_frame_and_charts():
    """FC-19: UUID, StrEnum, IntEnum, bool, list, dict, nested BaseModel."""
    async with init(Job):
        c1 = UUID("10000000-0000-4000-8000-000000000001")
        c2 = UUID("10000000-0000-4000-8000-000000000002")
        c3 = UUID("10000000-0000-4000-8000-000000000003")
        await Job(
            correlation_id=c1,
            status=JobStatus.OPEN,
            priority=JobPriority.HIGH,
            active=True,
            tags=["etl", "urgent"],
            meta={"retries": 1},
            owner=OwnerPart(name="Ann"),
        ).insert()
        await Job(
            correlation_id=c2,
            status=JobStatus.OPEN,
            priority=JobPriority.LOW,
            active=True,
            tags=["etl"],
            meta={"retries": 0},
            owner=OwnerPart(name="Bob"),
        ).insert()
        await Job(
            correlation_id=c3,
            status=JobStatus.DONE,
            priority=JobPriority.HIGH,
            active=False,
            tags=["archive"],
            meta={"retries": 2},
            owner=OwnerPart(name="Eva"),
        ).insert()

        active_rows = (
            await Job.find()
            .frame()
            .filter({"active": True})
            .select("owner.name", "correlation_id", "priority", "active")
            .sort("owner.name")
            .to_list()
        )
        assert [
            (
                r["owner"]["name"],
                r["correlation_id"].as_uuid(),
                r["priority"],
                r["active"],
            )
            for r in active_rows
        ] == [
            ("Ann", c1, 2, True),
            ("Bob", c2, 1, True),
        ]

        exploded = (
            await Job.find()
            .frame()
            .explode("tags")
            .group_by("tags")
            .agg(n=agg.Count())
            .sort("tags")
            .to_list()
        )
        assert exploded == [
            {"tags": "archive", "n": 1},
            {"tags": "etl", "n": 2},
            {"tags": "urgent", "n": 1},
        ]

        grouped_frame = (
            Job.find()
            .frame()
            .group_by("status")
            .agg(n=agg.Count())
            .sort("status")
        )
        grouped = await grouped_frame.to_list()
        assert grouped == [
            {"status": "done", "n": 1},
            {"status": "open", "n": 2},
        ]

        pdf = await grouped_frame.to_pandas()
        pldf = await grouped_frame.to_polars()
        arrow_tbl = await grouped_frame.to_arrow()
        assert pdf["status"].tolist() == ["done", "open"]
        assert pldf["status"].to_list() == ["done", "open"]
        assert arrow_tbl["status"].to_pylist() == ["done", "open"]

        chart = charts.bar(grouped, x="status", y="n")
        assert "<svg" in chart.svg()
        assert "open" in chart.html()
        assert "done" in chart.html()


async def test_optional_keep_nulls_true_vs_false_and_chart_gaps():
    """FC-21: keep_nulls True vs False, drop_nulls, fill_null, exports, chart gaps."""
    async with init(OptKeep, OptDrop):
        for model in (OptKeep, OptDrop):
            await model(name="a", val=10.0).insert()
            cleared = await model(name="b", val=20.0).insert()
            cleared.val = None
            await cleared.save()
            await model.get_pymongo_collection().insert_one({"name": "c"})
            await model(name="d", val=40.0).insert()

        keep_rows = await Frame(OptKeep).sort("name").to_list()
        drop_rows = await Frame(OptDrop).sort("name").to_list()

        # OptKeep retains explicit None on "b", while raw "c" lacks "val"
        assert "val" in keep_rows[1]
        assert keep_rows[1]["val"] is None
        assert "val" not in keep_rows[2]
        # OptDrop omits "val" on both cleared "b" and raw "c"
        assert "val" not in drop_rows[1]
        assert "val" not in drop_rows[2]

        for model in (OptKeep, OptDrop):
            dropped = (
                await Frame(model)
                .drop_nulls("val")
                .sort("name")
                .select("name", "val")
                .to_list()
            )
            assert [(r["name"], r["val"]) for r in dropped] == [
                ("a", 10.0),
                ("d", 40.0),
            ]

            filled = (
                await Frame(model)
                .fill_null(val=0.0)
                .sort("name")
                .select("name", "val")
                .to_list()
            )
            assert [(r["name"], r["val"]) for r in filled] == [
                ("a", 10.0),
                ("b", 0.0),
                ("c", 0.0),
                ("d", 40.0),
            ]

            base = Frame(model).sort("name").select("name", "val")
            pdf = await base.to_pandas()
            pldf = await base.to_polars()
            arrow_tbl = await base.to_arrow()
            assert pd.isna(pdf["val"].iloc[1])
            assert pd.isna(pdf["val"].iloc[2])
            assert pldf["val"].to_list() == [10.0, None, None, 40.0]
            assert arrow_tbl["val"].to_pylist() == [10.0, None, None, 40.0]

        line_chart = charts.line(keep_rows, x="name", y="val")
        bar_chart = charts.bar(keep_rows, x="name", y="val")
        assert "<svg" in line_chart.svg()
        assert "<svg" in bar_chart.svg()
        # Only non-null points "a" and "d" get bar rects
        assert bar_chart.svg().count('class="bc-bar"') == 2


async def test_state_management_and_revision_columns_in_frame():
    """FC-24: PlainDoc, TrackedDoc (state_management), and RevDoc (revision)."""
    async with init(PlainDoc, TrackedDoc, RevDoc):
        p = await PlainDoc(x=1).insert()
        p.x = 2
        await p.save()

        t = await TrackedDoc(x=1).insert()
        t.x = 2
        await t.save()

        r = await RevDoc(x=1).insert()
        r.x = 2
        await r.save()

        assert Frame(PlainDoc).columns == Frame(TrackedDoc).columns
        assert "_revision_id" not in Frame(PlainDoc).columns
        assert "_revision_id" not in Frame(TrackedDoc).columns
        assert "_revision_id" in Frame(RevDoc).columns

        (p_row,) = await Frame(PlainDoc).to_list()
        (t_row,) = await Frame(TrackedDoc).to_list()
        (r_row,) = await Frame(RevDoc).to_list()

        assert "_revision_id" not in p_row
        assert "_revision_id" not in t_row
        assert "_revision_id" in r_row
        assert r_row["_revision_id"] is not None

        with pytest.raises(QueryError) as caught:
            Frame(PlainDoc).select("_revision_id")
        assert caught.value.beanie_hint


async def test_field_alias_and_exclude_in_frame():
    """FC-29: Field(alias='fullName') and Field(exclude=True) in Frame."""
    async with init(AliasedRecord):
        await AliasedRecord(full_name="Ann", secret_note="hidden").insert()

        cols = Frame(AliasedRecord).columns
        assert "fullName" in cols
        assert "full_name" not in cols

        with pytest.raises(QueryError, match="fullName") as caught:
            Frame(AliasedRecord).select("full_name")
        assert caught.value.beanie_hint

        by_expr = (
            await Frame(AliasedRecord)
            .select(AliasedRecord.full_name)
            .to_list()
        )
        by_alias = await Frame(AliasedRecord).select("fullName").to_list()
        assert [r["fullName"] for r in by_expr] == ["Ann"]
        assert [r["fullName"] for r in by_alias] == ["Ann"]

        (full_row,) = await Frame(AliasedRecord).to_list()
        assert full_row["fullName"] == "Ann"
        assert "secret_note" not in full_row
