"""Contract tests for Session accepting any AuditSink implementation."""

from typing import get_type_hints

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import AuditEvent, AuditSink, MemoryAudit
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session
from tests.support.database import init_on, scratch_database
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.contract


class Order(Document):
    status: str = ""
    total: int = 0

    class Settings:
        name = "orders"


class _EventCollector:
    """Minimal AuditSink protocol implementation for contract verification."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def test_session_init_annotates_audit_as_audit_sink() -> None:
    hints = get_type_hints(Session.__init__)
    assert hints["audit"] is AuditSink


async def test_session_accepts_memory_audit_and_records_events() -> None:
    async with scratch_database("mcp_session_memory_audit") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"status": "paid", "total": 25})
        audit = MemoryAudit()
        session = Session(
            db,
            Privileges(),
            audit,
            QueryStore(),
            McpConfig(
                run=RunMode.LOCAL,
                local_role=AccessRole(
                    name="local",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("orders"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
            [Order],
        )
        assert session.audit is audit
        box = session.local_toolbox(auth="stdio")
        answer = await box.call("query", {"collection": "orders"})
        assert answer["ok"] is True
        assert [doc["total"] for doc in answer["documents"]] == [25]
        assert [event.operation for event in audit.events] == [
            "explain",
            "aggregate",
        ]
        assert all(
            event.collection == "orders" and event.ok is True
            for event in audit.events
        )
        assert audit.events[-1].affected == 1


async def test_session_accepts_custom_audit_sink_protocol() -> None:
    async with scratch_database("mcp_session_custom_audit") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"status": "new", "total": 10})
        collector = _EventCollector()
        session = Session(
            db,
            Privileges(),
            collector,
            QueryStore(),
            McpConfig(
                run=RunMode.LOCAL,
                local_role=AccessRole(
                    name="local",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("orders"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
            [Order],
        )
        assert session.audit is collector
        box = session.local_toolbox(auth="stdio")
        allowed = await box.call("query", {"collection": "orders"})
        assert allowed["ok"] is True
        refused = await box.call("query", {"collection": "secrets"})
        assert_refused(refused, "secrets")
        assert [
            (event.operation, event.collection, event.ok)
            for event in collector.events
        ] == [
            ("explain", "orders", True),
            ("aggregate", "orders", True),
            ("explain", "secrets", False),
        ]
        assert collector.events[-1].error is not None
        assert "secrets" in collector.events[-1].error
