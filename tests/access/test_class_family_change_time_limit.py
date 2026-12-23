"""Feature test (SEC-AUDIT S3-005): the read that finds the classes of a
change by object carries the time limit of the policy, as every other read."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

BEASTS = "s3_beasts"


class Beast(Document):
    name: str = ""

    class Settings:
        name = BEASTS
        is_root = True


class Wolf(Beast):
    howls: bool = True


class Commands(monitoring.CommandListener):
    def __init__(self) -> None:
        self.started_commands: list[dict[str, Any]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        self.started_commands.append(
            {"name": event.command_name, "command": dict(event.command)}
        )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


@pytest.fixture
async def seen() -> AsyncIterator[tuple[AsyncDatabase[Any], Commands]]:
    log = Commands()
    async with scratch_database("s3_family_time", listeners=[log]) as db:
        await init_on(db, Beast, Wolf)
        await Wolf(name="rex").insert()
        yield db, log


@pytest.mark.parametrize("dry_run", [True, False])
async def test_a_change_by_object_on_a_class_family_limits_every_read_in_time(
    seen: tuple[AsyncDatabase[Any], Commands], dry_run: bool
) -> None:
    db, log = seen
    service = DataService(
        db,
        Policy(mode=Mode.FULL, max_time_ms=4321),
        audit=MemoryAudit(),
        models={BEASTS: Beast},
    )
    log.started_commands.clear()
    await service.change(
        BEASTS, {"name": "rex"}, {"name": "max"}, many=True, dry_run=dry_run
    )
    distincts = [c for c in log.started_commands if c["name"] == "distinct"]
    assert distincts, "the change should have looked for the classes"
    for found in distincts:
        assert found["command"].get("maxTimeMS") == 4321
