"""Contract of `DataService` responses and audit records.

A fixed sequence of reads, writes, dry runs, and refusals on a real database;
each answer (`Page.to_dict()`, `WriteResult`, `Explained`, or error name and
text) and its audit event are checked against `service_answers.json`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import BeanieError
from beanie.platform.access._audit import AuditEvent, MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import (
    DataService,
    Explained,
    Page,
    WriteResult,
)
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.contract

ANSWERS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "service_answers.json").read_text()
)


def _plain(answer: Any) -> Any:
    if isinstance(answer, Page):
        return answer.to_dict()
    if isinstance(answer, WriteResult):
        return {
            "operation": answer.operation,
            "matched": answer.matched,
            "affected": answer.affected,
            "dry_run": answer.dry_run,
            "ids": answer.ids,
            "notes": list(answer.notes),
            "warnings": list(answer.warnings),
        }
    if isinstance(answer, Explained):
        return {
            "documents": answer.documents,
            "indexes": list(answer.indexes),
            "plan_has_command": "command" in answer.plan,
        }
    return answer


class Order(Document):
    id: int
    n: int = 0
    kind: str = ""
    card: str = ""
    memo: str = ""

    class Settings:
        name = "orders"


@pytest.fixture
async def orders_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_answers") as db:
        await init_on(db, Order)
        await db["orders"].insert_many(
            [
                {
                    "_id": i,
                    "n": i,
                    "kind": "a" if i % 2 else "b",
                    "card": f"4111-{i}",
                    "memo": "x" * 10,
                }
                for i in range(1, 8)
            ]
        )
        yield db


CASES: list[
    tuple[str, dict[str, Any], Mode, Callable[[DataService], Awaitable[Any]]]
] = [
    ("find_all", {}, Mode.FULL, lambda s: s.find("orders")),
    (
        "find_filter_sort_limit",
        {},
        Mode.FULL,
        lambda s: s.find("orders", {"kind": "a"}, sort={"n": -1}, limit=2),
    ),
    (
        "find_skip",
        {},
        Mode.FULL,
        lambda s: s.find("orders", {}, sort={"n": 1}, limit=3, skip=2),
    ),
    (
        "find_projection",
        {},
        Mode.FULL,
        lambda s: s.find("orders", {"n": 1}, projection={"n": 1, "kind": 1}),
    ),
    (
        "find_over_max_limit",
        {"max_limit": 3, "default_limit": 2},
        Mode.FULL,
        lambda s: s.find("orders", limit=50),
    ),
    (
        "find_skip_too_far",
        {"max_skip": 2},
        Mode.FULL,
        lambda s: s.find("orders", skip=5),
    ),
    (
        "find_skip_at_the_maximum",
        {"max_skip": 2},
        Mode.FULL,
        lambda s: s.find("orders", skip=2, limit=1),
    ),
    ("count", {}, Mode.FULL, lambda s: s.count("orders", {"kind": "a"})),
    ("distinct", {}, Mode.FULL, lambda s: s.distinct("orders", "kind")),
    (
        "aggregate_group",
        {},
        Mode.FULL,
        lambda s: s.aggregate(
            "orders",
            [
                {"$group": {"_id": "$kind", "total": {"$sum": "$n"}}},
                {"$sort": {"_id": 1}},
            ],
        ),
    ),
    (
        "aggregate_write_stage",
        {},
        Mode.FULL,
        lambda s: s.aggregate("orders", [{"$out": "x"}]),
    ),
    (
        "explain",
        {},
        Mode.FULL,
        lambda s: s.explain("orders", [{"$match": {"n": 1}}]),
    ),
    (
        "insert_dry",
        {},
        Mode.FULL,
        lambda s: s.insert("orders", [{"_id": 100, "n": 100}], dry_run=True),
    ),
    (
        "update_dry",
        {},
        Mode.FULL,
        lambda s: s.update(
            "orders",
            {"kind": "a"},
            {"$set": {"memo": "y"}},
            many=True,
            dry_run=True,
        ),
    ),
    (
        "update_one_expected",
        {},
        Mode.FULL,
        lambda s: s.update(
            "orders", {"n": 1}, {"$set": {"memo": "y"}}, expected_count=1
        ),
    ),
    (
        "update_expected_wrong",
        {},
        Mode.FULL,
        lambda s: s.update(
            "orders",
            {"kind": "a"},
            {"$set": {"memo": "z"}},
            many=True,
            expected_count=1,
        ),
    ),
    (
        "update_read_only",
        {},
        Mode.READ_ONLY,
        lambda s: s.update("orders", {"n": 1}, {"$set": {"memo": "q"}}),
    ),
    (
        "delete_dry",
        {},
        Mode.FULL,
        lambda s: s.delete("orders", {"kind": "b"}, many=True, dry_run=True),
    ),
    (
        "delete_hard",
        {},
        Mode.FULL,
        lambda s: s.delete("orders", {"n": 7}, hard=True),
    ),
]


def _entry(event: AuditEvent) -> dict[str, Any]:
    return {
        "operation": event.operation,
        "ok": event.ok,
        "detail": json.loads(json.dumps(event.detail, default=str)),
        "error": event.error,
    }


async def _run_all(db: AsyncDatabase[Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, options, mode, call in CASES:
        audit = MemoryAudit()
        data = DataService(
            db,
            Policy(mode=mode, **options),
            audit=audit,
            models={"orders": Order},
        )
        try:
            answer = _plain(await call(data))
        except BeanieError as error:
            answer = {
                "error": type(error).__name__,
                "message": str(error)[:200],
            }
        found[name] = {"answer": answer, "journal": _entry(audit.events[-1])}
    return found


async def test_service_answers_match_pinned_contract(
    orders_db: AsyncDatabase[Any],
) -> None:
    assert await _run_all(orders_db) == ANSWERS


def test_pinned_contract_file_has_row_for_every_case() -> None:
    assert sorted(ANSWERS) == sorted(name for name, *_ in CASES)
