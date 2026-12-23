"""Feature tests: the text of a failure the client reads is the text the panel
shows (scrubbed, bounded, one mapping)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import JournalError
from beanie.platform.access import describe_error
from beanie.platform.access._journal import Journal
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.admin import failpoint_database
from tests.support.database import init_on, scratch_database
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature

SCHEME = "mongodb"
URI = f"{SCHEME}://reader:hunter2@db.internal/shop"


class Order(Document):
    number: int = 0
    state: str = ""

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_failure_text") as db:
        yield db


async def test_a_connection_string_in_an_error_is_not_shown(
    shop: AsyncDatabase[Any],
) -> None:
    box = Toolbox(DataService(shop, Policy(mode=Mode.READ_ONLY), models={}))
    answer = await box.call(
        "describe", {"topic": "collection", "collection": URI}
    )
    assert answer["ok"] is False
    assert "hunter2" not in str(answer)
    assert "<redacted-uri>" in answer["error"]


async def test_a_long_error_is_cut(shop: AsyncDatabase[Any]) -> None:
    box = Toolbox(DataService(shop, Policy(mode=Mode.READ_ONLY), models={}))
    answer = await box.call(
        "describe", {"topic": "collection", "collection": "n" * 3000}
    )
    assert answer["ok"] is False
    assert len(answer["error"]) <= 500


async def test_a_journal_that_cannot_be_written_reads_as_in_the_panel() -> (
    None
):
    async with failpoint_database("mcp_jf") as db:
        await init_on(db, Order)
        await db["orders"].insert_many([{"number": 1}, {"number": 2}])
        journal = Journal(db)
        box = Toolbox(
            DataService(
                db,
                Policy(mode=Mode.NO_DELETE),
                models={"orders": Order},
                journal=journal,
            )
        )
        async with failpoint(
            db.client, data={"failCommands": ["insert"], "errorCode": 13}
        ):
            answer = await box.call(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "orders",
                    "filter": {"number": 1},
                    "update": {"$set": {"state": "paid"}},
                },
            )
            with pytest.raises(JournalError) as raised:
                await journal.begin(
                    action="update",
                    collection="orders",
                    doc_ids=[],
                    detail={},
                )
    shown = describe_error(raised.value)
    assert answer["ok"] is False
    assert answer["error"] in shown
    assert answer["hint"] in shown
    assert "nothing was changed" in answer["error"]
    assert "internal error" not in answer["error"]
