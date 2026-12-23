"""Feature tests for the audited write wrapper using a real edit journal."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie.exceptions import AccessError, ExpectedCountError, JournalError
from beanie.platform.access._audited import audited
from beanie.platform.access._journal import Journal
from tests.support.admin import refuse_edit_log_writes

pytestmark = pytest.mark.feature

ENTRY: dict[str, Any] = {
    "user": "ann",
    "action": "update",
    "collection": "orders",
    "doc_ids": [1],
    "detail": {"x": 1},
}


class WriteOutcome:
    affected = 3


def counted(outcome: Any) -> int:
    return outcome.affected if isinstance(outcome, WriteOutcome) else 0


async def test_a_good_write_is_logged_before_and_closed_after(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)
    seen_before: list[str] = []

    async def write() -> WriteOutcome:
        rows = await journal.entries("orders", 1)
        seen_before.extend(row.status for row in rows)
        return WriteOutcome()

    result = await audited(journal, **ENTRY, write=write, affected=counted)
    assert isinstance(result, WriteOutcome)
    assert seen_before == ["pending"]
    [done] = await journal.entries("orders", 1)
    assert done.status == "done"
    assert done.affected == 3
    assert done.user == "ann"


async def test_a_refused_write_closes_the_entry_as_failed_and_raises(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)

    async def write() -> None:
        await asyncio.sleep(0)
        raise ExpectedCountError(1, 0)

    with pytest.raises(ExpectedCountError) as caught:
        await audited(journal, **ENTRY, write=write, affected=counted)
    assert "expected 1" in str(caught.value)
    assert caught.value.beanie_hint
    [failed] = await journal.entries("orders", 1)
    assert failed.status == "failed"
    assert failed.affected == 0
    assert failed.error is not None
    assert "expected 1" in failed.error


@pytest.mark.parametrize(
    "problem, expected",
    [
        (AccessError("no"), "no"),
        (
            PyMongoError("down"),
            "the database refused the request (PyMongoError)",
        ),
    ],
)
async def test_access_and_driver_errors_are_closed_and_raised(
    scratch_db: AsyncDatabase[Any], problem: Exception, expected: str
) -> None:
    journal = Journal(scratch_db)

    async def write() -> None:
        await asyncio.sleep(0)
        raise problem

    with pytest.raises(type(problem)):
        await audited(journal, **ENTRY, write=write, affected=counted)
    [failed] = await journal.entries("orders", 1)
    assert failed.status == "failed"
    assert failed.affected == 0
    assert failed.error is not None
    assert expected in failed.error


async def test_a_log_that_cannot_be_written_stops_before_the_write(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)
    await refuse_edit_log_writes(scratch_db)
    ran: list[bool] = []

    async def write() -> None:
        await asyncio.sleep(0)
        ran.append(True)

    with pytest.raises(JournalError) as caught:
        await audited(journal, **ENTRY, write=write, affected=counted)
    assert "nothing was changed" in caught.value.message
    assert caught.value.beanie_hint
    assert ran == []


async def test_other_errors_are_not_caught_unless_asked(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)

    async def write() -> None:
        await asyncio.sleep(0)
        raise KeyError("bug")

    with pytest.raises(KeyError):
        await audited(journal, **ENTRY, write=write, affected=counted)
    [pending] = await journal.entries("orders", 1)
    assert pending.status == "pending"


async def test_a_host_action_may_catch_everything_and_say_it_in_its_words(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)

    async def write() -> None:
        await asyncio.sleep(0)
        raise KeyError("bug")

    with pytest.raises(KeyError):
        await audited(
            journal,
            **ENTRY,
            write=write,
            catch=(Exception,),
            describe=lambda error: (
                f"the action failed: {type(error).__name__}"
            ),
            affected=lambda outcome: 0,
        )
    [failed] = await journal.entries("orders", 1)
    assert failed.status == "failed"
    assert failed.error == "the action failed: KeyError"


async def test_the_count_can_come_from_somewhere_else_than_the_result(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)

    async def write() -> str:
        await asyncio.sleep(0)
        return "text"

    await audited(
        journal, **ENTRY, write=write, affected=lambda outcome: len(outcome)
    )
    [done] = await journal.entries("orders", 1)
    assert done.status == "done"
    assert done.affected == 4


async def test_without_a_journal_the_write_is_made_and_nothing_is_logged(
    scratch_db: AsyncDatabase[Any],
) -> None:
    made: list[int] = []

    async def write() -> WriteOutcome:
        await asyncio.sleep(0)
        made.append(1)
        return WriteOutcome()

    result = await audited(None, **ENTRY, write=write, affected=counted)
    assert isinstance(result, WriteOutcome)
    assert made == [1]
    assert await Journal(scratch_db).entries("orders", 1) == []


async def test_a_log_that_fails_on_closing_does_not_hide_the_failed_write(
    scratch_db: AsyncDatabase[Any],
) -> None:
    journal = Journal(scratch_db)

    async def write() -> None:
        # the entry was written; from here the edit log refuses writes
        await refuse_edit_log_writes(scratch_db)
        raise ExpectedCountError(1, 0)

    with pytest.raises(ExpectedCountError):
        await audited(journal, **ENTRY, write=write, affected=counted)
