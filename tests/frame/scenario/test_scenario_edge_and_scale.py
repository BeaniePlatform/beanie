"""Frame export parity, empty DB, pagination, Unicode/truncation, concurrency,
collection drop recovery, and unreachable/timeout scenarios
(FC-52, FC-53, FC-54, FC-56, FC-59, FC-60, FC-68)."""

from __future__ import annotations

import asyncio
import math
import xml.etree.ElementTree as ET
from decimal import Decimal
from typing import Any

import pytest
from bson import Decimal128, ObjectId
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from beanie import Document, agg, charts
from beanie.database import Database, add_database
from beanie.exceptions import ChartError, ExternalError
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    unique_database_name,
)
from tests.support.servers import closed_url

pytestmark = pytest.mark.scenario


class ExportTarget(Document):
    code: str


class ExportMetaPart(BaseModel):
    region: str
    rank: int


class ExportRecord(Document):
    label: str
    amount: Decimal
    tags: set[str]
    meta: ExportMetaPart
    target: Link[ExportTarget] | None = None
    note: str | None = None


class EmptyOrder(Document):
    category: str
    total: float


class SeqEvent(Document):
    seq: int


class UnicodeItem(Document):
    label: str
    score: float


class PoolCounter(Document):
    group: str
    val: int


class DropMetric(Document):
    name: str
    value: float


class TimeoutOrder(Document):
    code: str
    amount: int


def _normalize_null(val: Any) -> Any:
    if isinstance(val, float) and math.isnan(val):
        return None
    if isinstance(val, list):
        return sorted(val)
    return val


async def test_export_parity_across_pandas_polars_and_arrow():
    """FC-52: ObjectId, Decimal128, DBRef/Link, set, nested BaseModel, sparse keys, and empty."""
    async with init(ExportTarget, ExportRecord):
        target = await ExportTarget(code="T1").insert()
        first = await ExportRecord(
            label="full",
            amount=Decimal("12.50"),
            tags={"alpha", "beta"},
            meta=ExportMetaPart(region="EU", rank=1),
            target=target,
            note="present",
        ).insert()
        # Insert a sparse row directly omitting optional keys (`note`, `target`)
        sparse_id = ObjectId()
        await ExportRecord.get_pymongo_collection().insert_one(
            {
                "_id": sparse_id,
                "label": "sparse",
                "amount": Decimal128(first.amount),
                "tags": ["gamma"],
                "meta": {"region": "US", "rank": 2},
            }
        )

        frame = Frame(ExportRecord, links=False).sort("label")
        pdf = await frame.to_pandas()
        pldf = await frame.to_polars()
        arrow_tbl = await frame.to_arrow()

        expected_cols = sorted(pdf.columns.tolist())
        assert "id" in expected_cols
        assert "_id" not in expected_cols
        assert sorted(pldf.columns) == expected_cols
        assert sorted(arrow_tbl.column_names) == expected_cols

        pd_rows = pdf.to_dict(orient="records")
        pl_rows = pldf.to_dicts()
        pa_rows = arrow_tbl.to_pylist()

        assert len(pd_rows) == len(pl_rows) == len(pa_rows) == 2

        for idx in range(2):
            for col in expected_cols:
                v_pd = _normalize_null(pd_rows[idx][col])
                v_pl = _normalize_null(pl_rows[idx][col])
                v_pa = _normalize_null(pa_rows[idx][col])
                assert v_pd == v_pl == v_pa

        # Verify specific conversions on full row
        full_row = pa_rows[0]
        assert full_row["id"] == str(first.id)
        assert full_row["amount"] == Decimal("12.50")
        assert full_row["target"] == {
            "collection": ExportTarget.beanie_model.collection_name,
            "id": str(target.id),
        }
        assert full_row["meta"] == {"region": "EU", "rank": 1}
        assert sorted(full_row["tags"]) == ["alpha", "beta"]
        assert pa_rows[1]["note"] is None
        assert pa_rows[1]["target"] is None

        # Empty result query -> 0-row tables in all three formats
        empty_frame = Frame(ExportRecord).filter(ExportRecord.label == "none")
        assert len(await empty_frame.to_pandas()) == 0
        assert len(await empty_frame.to_polars()) == 0
        assert (await empty_frame.to_arrow()).num_rows == 0


async def test_empty_db_frame_queries_and_charts_error_with_hint():
    """FC-53: Empty collection returns [], 0, 0-row tables; charts raise ChartError with hint."""
    async with init(EmptyOrder):
        rows = await EmptyOrder.find().frame().to_list()
        assert rows == []
        assert await EmptyOrder.find().frame().count().value() == 0
        grouped = (
            await EmptyOrder.find()
            .frame()
            .group_by("category")
            .agg(s=agg.Sum("total"))
            .to_list()
        )
        assert grouped == []

        pdf = await EmptyOrder.find().frame().to_pandas()
        pldf = await EmptyOrder.find().frame().to_polars()
        arrow_tbl = await EmptyOrder.find().frame().to_arrow()
        assert len(pdf) == 0
        assert len(pldf) == 0
        assert arrow_tbl.num_rows == 0

        for empty_input in (rows, grouped, pdf, pldf, arrow_tbl):
            for call in (
                lambda data=empty_input: charts.line(
                    data, x="category", y="total"
                ),
                lambda data=empty_input: charts.bar(
                    data, x="category", y="total"
                ),
                lambda data=empty_input: charts.histogram(data, x="total"),
            ):
                with pytest.raises(ChartError) as caught:
                    call()
                assert caught.value.beanie_hint


async def test_pagination_skip_limit_tail_to_list_length_and_sample():
    """FC-54: Exact slices for skip, limit, tail, to_list(length=...), and sample."""
    async with init(SeqEvent):
        await SeqEvent.insert_many([SeqEvent(seq=i) for i in range(1, 26)])
        base = SeqEvent.find().frame().sort("seq")

        assert [r["seq"] for r in await base.skip(0).limit(5).to_list()] == [
            1,
            2,
            3,
            4,
            5,
        ]
        assert [r["seq"] for r in await base.skip(20).limit(10).to_list()] == [
            21,
            22,
            23,
            24,
            25,
        ]
        assert await base.skip(30).limit(5).to_list() == []
        assert [r["seq"] for r in await base.tail(3).to_list()] == [23, 24, 25]
        assert [r["seq"] for r in await base.to_list(length=4)] == [1, 2, 3, 4]

        sampled = await SeqEvent.find().frame().sample(5).to_list()
        sampled_seqs = [r["seq"] for r in sampled]
        assert len(sampled_seqs) == 5
        assert len(set(sampled_seqs)) == 5
        assert all(1 <= s <= 25 for s in sampled_seqs)


async def test_unicode_and_long_labels_through_frame_into_funnel_and_bar():
    """FC-56: CJK, Cyrillic, Arabic RTL, emoji, 90-char label, 180-char title."""
    long_label = "L" * 90
    long_title = "T" * 180
    labels = ["東京", "Москва", "القاهرة", "🚀 launch", long_label]

    async with init(UnicodeItem):
        for idx, lbl in enumerate(labels, start=1):
            await UnicodeItem(label=lbl, score=float(idx * 10)).insert()

        rows = (
            await UnicodeItem.find()
            .frame()
            .group_by("label")
            .agg(score=agg.Sum("score"))
            .sort("-score")
            .to_list()
        )
        got_labels = {r["label"] for r in rows}
        assert got_labels == set(labels)

        funnel_chart = charts.funnel(
            rows, x="label", y="score", accent=long_label, title=long_title
        )
        funnel_svg = funnel_chart.svg()
        for tok in ("東京", "Москва", "القاهرة", "🚀 launch"):
            assert tok in funnel_svg
        # Truncated drawn <text> title/label: full 180-char title and 90-char label are shortened
        assert long_title not in funnel_svg
        root = ET.fromstring(funnel_svg)
        drawn_texts = [
            el.text
            for el in root.iter()
            if el.tag.endswith("text") and el.text
        ]
        assert all(len(t) <= 120 for t in drawn_texts)
        assert not any(t == long_label for t in drawn_texts)
        assert any(t.startswith("L" * 20) for t in drawn_texts)
        assert any(t.startswith("T" * 100) for t in drawn_texts)
        # Accent matched the un-truncated step name
        assert "bc-accent" in funnel_svg or "accent" in funnel_chart.html(
            id="u"
        )

        bar_svg = charts.bar(
            rows, x="label", y="score", title=long_title
        ).svg()
        for tok in ("東京", "Москва", "القاهرة", "🚀 launch"):
            assert tok in bar_svg
        assert long_title not in bar_svg


async def test_concurrent_multi_db_frame_aggregations_and_writers_no_leakage():
    """FC-59: Concurrent writers and Frame aggregations across db_a and db_b never leak."""
    async with (
        init(PoolCounter) as db_a_handle,
        scratch_database("fc59_b") as db_b,
    ):
        db_a = db_a_handle.database
        await add_database(db_b, document_models=[PoolCounter])

        await PoolCounter(group="a", val=10).insert()
        async with Database(db_b):
            await PoolCounter(group="b", val=100).insert()

        shared_base_a = (
            Frame(PoolCounter).group_by("group").agg(total=agg.Sum("val"))
        )
        async with Database(db_b):
            shared_base_b = (
                Frame(PoolCounter).group_by("group").agg(total=agg.Sum("val"))
            )

        async def writer() -> None:
            for i in range(5):
                await PoolCounter(group="a", val=i + 1).insert()
                async with Database(db_b):
                    await PoolCounter(group="b", val=(i + 1) * 10).insert()
                await asyncio.sleep(0)

        async def reader(index: int) -> tuple[str, list[dict[str, Any]]]:
            if index % 2 == 0:
                async with Database(db_a):
                    rows = await shared_base_a.to_list()
                    return ("a", rows)
            async with Database(db_b):
                rows = await shared_base_b.to_list()
                return ("b", rows)

        results = await asyncio.gather(
            writer(), *(reader(i) for i in range(10))
        )
        for item in results[1:]:
            assert isinstance(item, tuple)
            expected_group, rows = item
            assert [r["group"] for r in rows] == [expected_group]
            if expected_group == "a":
                assert 10 <= rows[0]["total"] <= 25
            else:
                assert 100 <= rows[0]["total"] <= 250


async def test_frame_recovers_after_collection_drop_and_reinsert():
    """FC-60: Frame.to_list() and explain() recover cleanly after collection drop and re-insert."""
    async with init(DropMetric):
        await DropMetric(name="cpu", value=42.0).insert()
        frame = Frame(DropMetric).sort("name")

        before = await frame.to_list()
        assert len(before) == 1
        assert before[0]["value"] == 42.0
        assert "queryPlanner" in await frame.explain()

        await DropMetric.get_pymongo_collection().drop()
        assert await frame.to_list() == []
        assert "queryPlanner" in await frame.explain()

        await DropMetric(name="mem", value=77.5).insert()
        after = await frame.to_list()
        assert len(after) == 1
        assert after[0]["name"] == "mem"
        assert after[0]["value"] == 77.5


async def test_unreachable_endpoint_and_tight_timeout_error_then_recover():
    """FC-68: Unreachable endpoint and tight maxTimeMS raise ExternalError + __cause__; immutable Frame recovers."""
    # 1. Unreachable endpoint with short serverSelectionTimeoutMS
    bad_client: AsyncMongoClient[Any] = AsyncMongoClient(
        closed_url("mongodb"), serverSelectionTimeoutMS=200
    )
    bad_db = bad_client[unique_database_name("fc68_unreachable")]
    try:
        await init_on(bad_db, TimeoutOrder, fast_start=True)
        unreachable_frame = TimeoutOrder.find().frame()

        with pytest.raises(ExternalError) as list_err:
            await unreachable_frame.to_list()
        assert isinstance(list_err.value.__cause__, PyMongoError)
        assert list_err.value.beanie_hint

        with pytest.raises(ExternalError) as explain_err:
            await unreachable_frame.explain()
        assert isinstance(explain_err.value.__cause__, PyMongoError)
        assert explain_err.value.beanie_hint
    finally:
        await bad_client.close()

    # 2. Live DB with tight maxTimeMS=1 on a heavy server-side expansion pipeline, then recover
    async with init(TimeoutOrder):
        await TimeoutOrder(code="ok", amount=42).insert()
        live_frame = TimeoutOrder.find().frame()

        heavy_frame = (
            TimeoutOrder.find()
            .frame(maxTimeMS=1)
            .with_columns(
                span=agg.Op("$range", 0, 50000),
            )
            .explode("span")
            .with_columns(
                inner=agg.Op("$range", 0, 500),
            )
            .explode("inner")
        )
        with pytest.raises(ExternalError) as timeout_err:
            await heavy_frame.to_list()
        assert isinstance(timeout_err.value.__cause__, PyMongoError)
        assert timeout_err.value.beanie_hint

        # 3. Immutable live Frame still succeeds cleanly
        rows = await live_frame.to_list()
        assert len(rows) == 1
        assert rows[0]["code"] == "ok"
        assert rows[0]["amount"] == 42
