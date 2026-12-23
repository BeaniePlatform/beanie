"""Cross-surface parity between Python Frame and MCP code-mode frame() (FC-49)."""

from __future__ import annotations

import datetime as dt

import pytest

from beanie import Document, agg
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.scenario


class Order(Document):
    plan: str
    country: str
    amount: float
    placed: dt.datetime

    class Settings:
        name = "orders"


class SoftNote(Document):
    title: str

    class Settings:
        name = "notes"
        use_soft_delete = True


async def test_python_frame_and_mcp_code_mode_parity_and_soft_delete_difference():
    """FC-49: Python Frame and MCP code-mode frame() match on analytics; soft-delete differs by design."""
    async with scratch_database("fc49_mcp_parity") as db:
        await init_on(db, Order, SoftNote)

        d1 = dt.datetime(2026, 3, 1, 9, 0, tzinfo=dt.UTC)
        d2 = dt.datetime(2026, 3, 1, 15, 0, tzinfo=dt.UTC)
        d3 = dt.datetime(2026, 3, 2, 11, 0, tzinfo=dt.UTC)
        await Order.insert_many(
            [
                Order(plan="pro", country="NL", amount=100.0, placed=d1),
                Order(plan="pro", country="NL", amount=50.0, placed=d2),
                Order(plan="pro", country="DE", amount=75.0, placed=d3),
                Order(plan="free", country="NL", amount=10.0, placed=d1),
            ]
        )

        live_note = await SoftNote(title="live").insert()
        deleted_note = await SoftNote(title="gone").insert()
        await deleted_note.delete()
        assert live_note.id is not None

        assistant = LocalAssistant(
            db,
            "orders:view,query",
            "notes:view,query",
            models=(Order, SoftNote),
        )

        # 1. Analytics query: filter, time_bucket, group_by, agg(Sum, Count), sort, limit
        py_rows = (
            await Order.find()
            .frame()
            .filter(Order.plan == "pro")
            .time_bucket("placed", "day", by="country", as_="day")
            .agg(revenue=agg.Sum("amount"), n=agg.Count())
            .sort("country", "day")
            .limit(10)
            .to_list()
        )
        mcp_reply = await assistant.call(
            "query",
            {
                "code": (
                    'frame("orders")'
                    '.filter({"plan": "pro"})'
                    '.time_bucket("placed", "day", by="country", as_="day")'
                    '.agg(revenue=Sum("amount"), n=Count())'
                    '.sort("country", "day")'
                    ".limit(10)"
                )
            },
        )
        assert mcp_reply["ok"] is True, mcp_reply
        # Normalize timestamps to ISO strings for comparison (MCP serializes datetimes to ISO strings)
        py_normalized = [
            {
                "country": r["country"],
                "day": r["day"].date().isoformat(),
                "revenue": r["revenue"],
                "n": r["n"],
            }
            for r in py_rows
        ]
        mcp_normalized = [
            {
                "country": r["country"],
                "day": str(r["day"])[:10],
                "revenue": r["revenue"],
                "n": r["n"],
            }
            for r in mcp_reply["documents"]
        ]
        assert (
            mcp_normalized
            == py_normalized
            == [
                {
                    "country": "DE",
                    "day": "2026-03-02",
                    "revenue": 75.0,
                    "n": 1,
                },
                {
                    "country": "NL",
                    "day": "2026-03-01",
                    "revenue": 150.0,
                    "n": 2,
                },
            ]
        )

        # 2. Soft-delete Note: Python Frame excludes soft-deleted rows; MCP with model
        # also excludes soft-deleted rows by default and exposes them with with_deleted=True.
        py_count = await SoftNote.find().frame().count().value()
        assert py_count == 1

        mcp_note_reply = await assistant.call(
            "query", {"code": 'frame("notes").count()'}
        )
        assert mcp_note_reply["ok"] is True, mcp_note_reply
        assert mcp_note_reply["documents"][0]["count"] == 1

        mcp_with_deleted = await assistant.call(
            "query", {"code": 'frame("notes").count()', "with_deleted": True}
        )
        assert mcp_with_deleted["ok"] is True, mcp_with_deleted
        assert mcp_with_deleted["documents"][0]["count"] == 2
