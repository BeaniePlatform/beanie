"""What `refresh()` refuses and in which order: a wrong strategy first (before
the database is read), then a missing id or baseline, then a row that is not
there (also a soft-deleted one)."""

import pytest

from beanie import Document
from beanie.documents import MergeStrategy
from beanie.exceptions import (
    DocumentNotFoundError,
    DocumentNotSavedError,
    StateManagementOffError,
    StateNotSavedError,
    UpdateError,
)
from tests.support.database import init

pytestmark = pytest.mark.feature


class Ticket(Document):
    title: str = "n"
    hits: int = 0

    class Settings:
        use_state_management = True


class SoftTicket(Document):
    title: str = "s"

    class Settings:
        use_soft_delete = True
        use_state_management = True


class PlainTicket(Document):
    title: str = "p"


@pytest.fixture
async def database():
    async with init(Ticket, SoftTicket, PlainTicket) as database:
        yield database


async def two_copies(model=Ticket, **fields):
    stored = await model(**fields).insert()
    return stored, await model.get(stored.id)


@pytest.mark.parametrize("bad", ["nope", 1, None, object()])
async def test_a_wrong_strategy_is_refused_before_the_database(database, bad):
    ghost = Ticket()
    with pytest.raises(UpdateError) as caught:
        await ghost.refresh(merge_strategy=bad)
    assert "invalid merge strategy" in str(caught.value).lower()
    # it is also first against a row that does not exist
    with pytest.raises(UpdateError):
        await Ticket(id="6" * 24).refresh(merge_strategy=bad)


async def test_refresh_refuses_a_wrong_strategy_with_the_new_name_in_the_hint(
    database,
):
    ticket = await Ticket(title="a").insert()
    with pytest.raises(UpdateError) as caught:
        await ticket.refresh(merge_strategy="both")
    assert "refresh(" in str(caught.value.beanie_hint)
    assert "sync(" not in str(caught.value.beanie_hint)


async def test_a_document_without_an_id_is_not_saved(database):
    for strategy in (MergeStrategy.REMOTE, MergeStrategy.LOCAL):
        with pytest.raises(DocumentNotSavedError):
            await Ticket().refresh(merge_strategy=strategy)


async def test_refresh_of_a_document_without_an_id_names_refresh(database):
    with pytest.raises(DocumentNotSavedError) as caught:
        await Ticket(title="x").refresh()
    assert "refresh()" in str(caught.value.beanie_hint)
    assert "sync" not in str(caught.value.beanie_hint)
    assert "sync" not in str(caught.value)


async def test_local_without_a_baseline_is_refused_before_the_read(database):
    # the id is set by hand and no such row exists: the baseline check comes
    # before the read, so it is not "not found"
    hand_made = Ticket(id="6" * 24)
    with pytest.raises(StateNotSavedError):
        await hand_made.refresh(merge_strategy=MergeStrategy.LOCAL)


async def test_a_missing_row_is_not_found(database):
    _, local = await two_copies()
    await Ticket.get_pymongo_collection().delete_many({})
    for strategy in (MergeStrategy.REMOTE, MergeStrategy.LOCAL):
        with pytest.raises(DocumentNotFoundError):
            await local.refresh(merge_strategy=strategy)
    with pytest.raises(DocumentNotFoundError):
        await Ticket(id="6" * 24).refresh()


async def test_refresh_of_a_removed_row_is_not_found(database):
    ticket = await Ticket(title="a").insert()
    await Ticket.find_one(Ticket.id == ticket.id).delete()
    with pytest.raises(DocumentNotFoundError):
        await ticket.refresh()


async def test_a_soft_deleted_row_counts_as_not_found(database):
    stored, local = await two_copies(SoftTicket)
    await stored.delete()
    assert stored.is_deleted()
    with pytest.raises(DocumentNotFoundError):
        await local.refresh()
    with pytest.raises(DocumentNotFoundError):
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)


async def test_a_document_that_was_never_saved_is_refused_by_the_local_strategy(
    database,
):
    with pytest.raises(DocumentNotSavedError):
        await Ticket().refresh(merge_strategy=MergeStrategy.LOCAL)


async def test_a_document_deleted_in_the_database_is_not_found_by_the_local_strategy(
    database,
):
    remote, local = await two_copies()
    await remote.delete()

    with pytest.raises(DocumentNotFoundError):
        await local.refresh(merge_strategy=MergeStrategy.LOCAL)


async def test_the_local_strategy_without_state_management_is_the_state_off_error(
    database,
):
    for plain in (await PlainTicket().insert(), PlainTicket()):
        with pytest.raises(StateManagementOffError) as caught:
            await plain.refresh(merge_strategy=MergeStrategy.LOCAL)
        assert str(caught.value) == (
            "State management is turned off for this document"
        )
        assert caught.value.beanie_hint == (
            "Set use_state_management = True in the Settings of the class."
        )
    # the remote strategy needs no state
    stored = await PlainTicket().insert()
    await stored.refresh(merge_strategy=MergeStrategy.REMOTE)
