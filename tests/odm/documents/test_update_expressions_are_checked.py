"""A wrong update expression is refused with `UpdateError` and nothing is
written; the check is made once for every way a document is updated."""

import gc

import pytest

from beanie import Document
from beanie.actions import Update, before_event
from beanie.exceptions import UpdateError
from tests.support.database import init

pytestmark = pytest.mark.feature


CALLS: list[str] = []


class Counter(Document):
    total: int = 0

    @before_event(Update)
    def remember_the_hook(self) -> None:
        CALLS.append("hook")


@pytest.fixture
async def stored():
    async with init(Counter):
        counter = await Counter(total=1).insert()
        CALLS.clear()
        yield counter
    CALLS.clear()


@pytest.mark.parametrize(
    "expression, message",
    [
        ("total = 5", "Unsupported update expression"),
        ({"$set": 5}, "must be a mapping"),
        ({}, "empty mapping"),
        ([], "empty pipeline"),
    ],
    ids=["not a mapping", "operator body", "empty mapping", "empty pipeline"],
)
async def test_a_wrong_expression_is_refused_and_nothing_is_written(
    stored, expression, message
):
    with pytest.raises(UpdateError, match=message):
        await stored.update(expression)

    assert (await Counter.get(stored.id)).total == 1
    assert CALLS == []


async def test_an_update_without_a_change_is_refused_before_the_hooks(stored):
    with pytest.raises(UpdateError, match="no change"):
        await stored.update()

    assert CALLS == []


class Ledger(Document):
    total: int = 0

    class Settings:
        use_revision = True

    @before_event(Update)
    def remember_the_hook(self) -> None:
        CALLS.append("hook")


@pytest.mark.parametrize(
    "expression, message",
    [({}, "empty mapping"), ([], "empty pipeline")],
    ids=["empty mapping", "empty pipeline"],
)
async def test_a_class_with_a_revision_refuses_an_empty_expression(
    expression, message
):
    async with init(Ledger):
        ledger = await Ledger(total=1).insert()
        CALLS.clear()

        with pytest.raises(UpdateError, match=message):
            await ledger.update(expression)

        assert CALLS == []


async def test_a_class_with_a_revision_still_takes_a_touch():
    async with init(Ledger):
        ledger = await Ledger(total=1).insert()
        before = ledger.beanie_revision_id

        await ledger.update()

        assert ledger.beanie_revision_id != before


class Watched(Document):
    total: int = 0

    @before_event(Update)
    def refuse(self) -> None:
        raise RuntimeError("the hook fails")


async def test_a_hook_that_raises_leaves_no_query_that_was_never_awaited():
    async with init(Watched):
        watched = await Watched().insert()

        with pytest.raises(RuntimeError, match="the hook fails"):
            await watched.update({"$set": {"total": 1}})

        gc.collect()
