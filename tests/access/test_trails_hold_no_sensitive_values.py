"""Scenario: a model with a Sensitive field and soft delete, written and read
through the data service. The journal and the audit hold names and shapes,
never a stored value (also not the values a panel adds as extra text), and
the reads of the admin figures leave the marked rows out."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.fields import Sensitive
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._field_stats import compute_stats
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario

COLLECTION = "trail_patients"
VALUES = ("ssn-111-22-3333", "ssn-444-55-6666", "ssn-777-88-9999", "Ada")


class Patient(Document):
    name: str
    ssn: Sensitive[str]

    class Settings:
        name = COLLECTION
        use_soft_delete = True


@pytest.fixture
async def clinic() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_trail_sensitive") as db:
        await init_on(db, Patient)
        yield db


def _service(db: AsyncDatabase[Any], audit: MemoryAudit) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL, allow_hard_delete=True),
        audit=audit,
        models={COLLECTION: Patient},
        journal=Journal(db),
    )


async def test_no_door_of_a_write_leaves_a_stored_value_in_the_trails(
    clinic: AsyncDatabase[Any],
) -> None:
    audit = MemoryAudit()
    service = _service(clinic, audit)

    await service.insert(
        COLLECTION,
        [
            {"name": "Ada", "ssn": VALUES[0]},
            {"name": "Bob", "ssn": VALUES[1]},
        ],
    )
    await service.update(
        COLLECTION,
        {"ssn": VALUES[0]},
        {"$set": {"ssn": VALUES[2]}},
        journal_detail={"old": {"ssn": VALUES[0]}, "new": {"ssn": VALUES[2]}},
    )
    await service.delete(COLLECTION, {"ssn": VALUES[1]})
    await service.restore(COLLECTION, {"ssn": VALUES[1]})
    await service.delete(COLLECTION, {"ssn": VALUES[1]}, hard=True)

    rows = [
        row
        async for row in clinic[journal_collection(SERVICE_COLLECTION)].find(
            {}
        )
    ]
    assert {row["action"] for row in rows} >= {
        "insert",
        "update",
        "delete",
        "restore",
    }
    journal_text = json.dumps(rows, default=str)
    audit_text = json.dumps(
        [event.to_dict() for event in audit.events], default=str
    )
    for value in VALUES:
        assert value not in journal_text
        assert value not in audit_text


async def test_figures_of_a_field_leave_the_marked_rows_out(
    clinic: AsyncDatabase[Any],
) -> None:
    service = _service(clinic, MemoryAudit())
    await service.insert(
        COLLECTION,
        [{"name": "Ada", "ssn": VALUES[0]}, {"name": "Bob", "ssn": VALUES[1]}],
    )
    await service.delete(COLLECTION, {"name": "Bob"})

    stats = await compute_stats(service, COLLECTION, "name")
    assert json.dumps(stats, default=str).count("Bob") == 0
    assert "Ada" in json.dumps(stats, default=str)
