"""The state of a document after `refresh()`: the saved state is the one of
the database, so only local changes stay changes; the previous state is kept
as the settings say."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.documents import MergeStrategy
from tests.support.database import init

pytestmark = pytest.mark.feature


class Merge(Document):
    title: str = "TEST"
    total: int = 1

    class Settings:
        use_state_management = True


class Panel(BaseModel):
    size: int = 100
    label: str = "test"


class Sheet(Document):
    width: int
    height: int
    panel: Panel

    class Settings:
        use_state_management = True
        state_management_replace_objects = True


class Versioned(Document):
    title: str = "n"
    amount: int = 0

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class Unversioned(Document):
    title: str = "np"

    class Settings:
        use_state_management = True


class Remark(Document):
    title: str = "nn"
    note: str | None = None

    class Settings:
        use_state_management = True
        keep_nulls = False


@pytest.fixture
async def database():
    async with init(Merge, Sheet, Versioned, Unversioned, Remark) as database:
        yield database


async def two_copies(model=Merge, **fields):
    stored = await model(**fields).insert()
    return stored, await model.get(stored.id)


async def test_after_a_remote_refresh_nothing_counts_as_changed(database):
    remote, local = await two_copies()
    remote.total = 100
    await remote.save()

    await local.refresh()

    assert local.total == 100
    assert local.beanie_state.is_changed is False
    assert local.beanie_state.changes() == {}


async def test_after_a_local_refresh_only_the_local_changes_are_left(database):
    remote, local = await two_copies()
    local.title = "mine"
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.beanie_state.is_changed is True
    assert local.beanie_state.changes() == {"title": "mine"}


async def test_after_a_local_refresh_without_local_changes_nothing_is_changed(
    database,
):
    remote, local = await two_copies()
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert local.total == 100
    assert local.beanie_state.is_changed is False


async def test_save_changes_after_a_local_refresh_writes_the_local_change(
    database,
):
    remote, local = await two_copies()
    local.title = "mine"
    remote.total = 100
    await remote.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    await local.save_changes()

    stored = await Merge.get(local.id)
    assert stored.title == "mine"
    assert stored.total == 100
    assert local.beanie_state.is_changed is False


async def test_a_nested_model_stays_a_model_when_objects_are_replaced(
    database,
):
    stored = await Sheet(width=1, height=2, panel=Panel()).insert()
    local = await Sheet.get(stored.id)
    local.panel.size = 321
    stored.height = 22
    await stored.save()

    await local.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert isinstance(local.panel, Panel)
    assert local.panel.size == 321
    assert local.height == 22


async def test_after_a_refresh_the_baseline_is_the_stored_one_and_previous_is_kept(
    database,
):
    stored, local = await two_copies(Versioned, amount=1)
    before = local.beanie_state.saved_state
    stored.amount = 2
    await stored.save()
    await local.refresh()
    assert local.beanie_state.saved_state["amount"] == 2
    assert local.beanie_state.previous_saved_state == before
    assert local.beanie_state.is_changed is False


async def test_a_class_that_keeps_no_previous_has_none_after_a_refresh(
    database,
):
    stored, local = await two_copies(Unversioned)
    stored.title = "changed"
    await stored.save()
    await local.refresh()
    assert local.title == "changed"
    assert local.beanie_state.previous_saved_state is None
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.beanie_state.previous_saved_state is None


async def test_a_field_that_became_none_locally_stays_none_without_keep_nulls(
    database,
):
    stored, local = await two_copies(Remark, note="was set")
    local.note = None
    stored.title = "theirs"
    await stored.save()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert local.note is None
    assert local.title == "theirs"
    assert local.beanie_state.changes() == {"note": None}
    await local.save_changes()
    row = await Remark.get_pymongo_collection().find_one({"_id": local.id})
    assert "note" not in row
    assert row["title"] == "theirs"
