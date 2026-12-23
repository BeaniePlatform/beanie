"""A copy of a tracked document gets a state of its own, bound to the copy,
with the baseline its source had: edits of the copy are not edits of the
source and the other way round, and the copy lives on when its source is
freed."""

import copy
import gc
import weakref

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Ticket(Document):
    title: str = "n"
    hits: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


@pytest.fixture
async def database():
    async with init(Ticket) as database:
        yield database


@pytest.fixture
async def source(database):
    return await Ticket(title="a", hits=1).insert()


def test_a_copy_has_a_state_object_of_its_own(source):
    duplicate = source.model_copy()

    assert duplicate.beanie_state is not source.beanie_state
    assert source.beanie_state is source.beanie_state
    assert duplicate.beanie_state is duplicate.beanie_state


def test_an_edit_of_the_copy_is_not_an_edit_of_the_source(source):
    duplicate = source.model_copy()

    duplicate.hits = 5

    assert duplicate.beanie_state.changes() == {"hits": 5}
    assert source.beanie_state.changes() == {}
    assert source.beanie_state.is_changed is False


def test_an_edit_of_the_source_is_not_an_edit_of_the_copy(source):
    duplicate = source.model_copy()

    source.title = "b"

    assert source.beanie_state.changes() == {"title": "b"}
    assert duplicate.beanie_state.changes() == {}
    assert duplicate.beanie_state.is_changed is False


def test_a_snapshot_of_the_copy_leaves_the_source_baseline(source):
    duplicate = source.model_copy()
    duplicate.hits = 5

    duplicate.beanie_state.snapshot()

    assert duplicate.beanie_state.saved_state["hits"] == 5
    assert duplicate.beanie_state.previous_saved_state["hits"] == 1
    assert source.beanie_state.saved_state["hits"] == 1
    assert source.beanie_state.previous_saved_state is None


async def test_a_copy_that_outlives_its_source_keeps_answering(database):
    source = await Ticket(title="a", hits=1).insert()
    duplicate = source.model_copy()
    ref = weakref.ref(source)
    del source
    gc.collect()

    duplicate.hits = 9

    assert ref() is None
    assert duplicate.beanie_state.changes() == {"hits": 9}
    assert duplicate.beanie_state.is_changed is True


def _deep(document, how):
    if how == "deepcopy":
        return copy.deepcopy(document)
    return document.model_copy(deep=True)


@pytest.mark.parametrize("how", ["deepcopy", "model_copy"])
async def test_a_deep_copy_keeps_the_snapshot_of_its_moment(database, how):
    source = await Ticket.get((await Ticket(title="a", hits=1).insert()).id)
    source.beanie_state.saved_state
    duplicate = _deep(source, how)

    source.hits = 2
    await source.save()

    assert duplicate.beanie_state.saved_state["hits"] == 1
    assert duplicate.beanie_state.is_changed is False
    assert source.beanie_state.saved_state["hits"] == 2


@pytest.mark.parametrize("how", ["deepcopy", "model_copy"])
def test_a_deep_copy_keeps_the_database_of_its_source(source, how):
    duplicate = _deep(source, how)

    assert duplicate.remembered_database() is source.remembered_database()
    assert duplicate.remembered_database() is not None
