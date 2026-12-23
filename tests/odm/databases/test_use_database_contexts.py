"""`use_database` context and token isolation across tasks and nesting.

Each task entering `use_database` keeps its own context token: leaving a block
in a different task or without entering raises `UsageError` with a hint, and
two tasks sharing one `use_database` instance do not interfere with each other.
"""

import asyncio

import pytest

from beanie._odm.database_context import current_database
from beanie.database import Database
from beanie.exceptions import UsageError

pytestmark = pytest.mark.feature


async def test_an_exit_in_another_task_is_a_usage_error_with_a_hint(db):
    block = Database(db)
    entered = asyncio.Event()

    async def enter() -> None:
        block.__enter__()
        entered.set()
        await asyncio.sleep(0)

    task = asyncio.create_task(enter())
    await entered.wait()
    await task
    with pytest.raises(UsageError) as caught:
        block.__exit__(None, None, None)
    assert "another context" in str(caught.value)
    assert "same task" in caught.value.beanie_hint
    assert "test body" in caught.value.beanie_hint


async def test_one_object_in_two_tasks_resets_its_own_token(db):
    block = Database(db)
    both_in = asyncio.Barrier(2)
    seen = []

    async def work() -> None:
        async with block:
            await both_in.wait()
            seen.append(current_database())
            await asyncio.sleep(0.01)
        seen.append(current_database())

    await asyncio.gather(work(), work())
    assert seen.count(db) == 2
    assert seen.count(None) == 2
    assert current_database() is None


def test_blocks_of_one_object_nest(db):
    block = Database(db)
    with block:
        with block:
            assert current_database() is db
        assert current_database() is db
    assert current_database() is None


def test_an_exit_without_an_enter_is_a_usage_error(db):
    with pytest.raises(UsageError) as caught:
        Database(db).__exit__(None, None, None)
    assert "was not entered" in str(caught.value)
    assert "same task" in caught.value.beanie_hint
    assert "test body" in caught.value.beanie_hint
