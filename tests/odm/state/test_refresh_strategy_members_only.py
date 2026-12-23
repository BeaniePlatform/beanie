"""`refresh()` and the old name `sync()` take a member of `MergeStrategy`
and nothing else: a plain string is refused before the database is read,
also `"local"` and `"remote"`, the values of the members."""

import pytest

from beanie import Document
from beanie.documents import MergeStrategy
from beanie.exceptions import UpdateError
from tests.support.database import init

pytestmark = pytest.mark.feature

HINT = (
    "Pass MergeStrategy.LOCAL or MergeStrategy.REMOTE, for example "
    "doc.refresh(merge_strategy=MergeStrategy.REMOTE)."
)


class Ticket(Document):
    title: str = "n"
    hits: int = 0

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Ticket) as database:
        yield database


async def stored_and_local():
    stored = await Ticket(hits=1).insert()
    local = await Ticket.get(stored.id)
    local.title = "mine"
    stored.hits = 5
    await stored.save()
    return stored, local


@pytest.mark.parametrize(
    "text", ["local", "remote", "LOCAL", "REMOTE", "nope", None, 1]
)
async def test_a_string_is_refused_by_refresh_before_the_database(
    database, text
):
    for ticket in (Ticket(), Ticket(id="6" * 24)):
        with pytest.raises(UpdateError) as caught:
            await ticket.refresh(merge_strategy=text)
        assert str(caught.value) == (
            f"invalid merge strategy {text!r}, use MergeStrategy.LOCAL or "
            "MergeStrategy.REMOTE"
        )
        assert caught.value.beanie_hint == HINT


@pytest.mark.parametrize("text", ["local", "remote"])
async def test_a_string_is_refused_by_the_old_name_sync_too(database, text):
    ticket = await Ticket(title="a", hits=1).insert()
    with (
        pytest.warns(DeprecationWarning, match="refresh"),
        pytest.raises(UpdateError) as caught,
    ):
        await ticket.sync(merge_strategy=text, with_deleted=False)
    assert str(caught.value) == (
        f"invalid merge strategy {text!r}, use MergeStrategy.LOCAL or "
        "MergeStrategy.REMOTE"
    )
    assert caught.value.beanie_hint == HINT


@pytest.mark.parametrize("text", ["local", "remote", None, 1])
async def test_a_string_is_refused_by_sync_before_the_database(database, text):
    ghost = Ticket(id="6" * 24)  # no such row: the check comes first
    with (
        pytest.warns(DeprecationWarning, match="refresh"),
        pytest.raises(UpdateError) as caught,
    ):
        await ghost.sync(merge_strategy=text)
    assert str(caught.value) == (
        f"invalid merge strategy {text!r}, use MergeStrategy.LOCAL or "
        "MergeStrategy.REMOTE"
    )
    assert caught.value.beanie_hint == HINT


async def test_a_refused_string_changes_nothing(database):
    _, local = await stored_and_local()
    with pytest.raises(UpdateError):
        await local.refresh(merge_strategy="local")
    assert (local.title, local.hits) == ("mine", 1)
    assert local.beanie_state.changes() == {"title": "mine"}


async def test_the_members_work(database):
    _, local = await stored_and_local()
    await local.refresh(merge_strategy=MergeStrategy.LOCAL)
    assert (local.title, local.hits) == ("mine", 5)
    assert local.beanie_state.changes() == {"title": "mine"}
    await local.refresh(merge_strategy=MergeStrategy.REMOTE)
    assert local.title == "n"
    assert local.beanie_state.is_changed is False


async def test_a_member_made_from_its_value_works(database):
    _, local = await stored_and_local()
    await local.refresh(merge_strategy=MergeStrategy("local"))
    assert (local.title, local.hits) == ("mine", 5)


async def test_the_old_name_sync_takes_a_member(database):
    ticket = await Ticket(title="a", hits=1).insert()
    await Ticket.find_one(Ticket.id == ticket.id).update({"$set": {"hits": 7}})
    ticket.title = "local"
    with pytest.warns(DeprecationWarning, match="refresh"):
        await ticket.sync(
            merge_strategy=MergeStrategy.LOCAL, with_deleted=False
        )
    assert (ticket.title, ticket.hits) == ("local", 7)


@pytest.mark.parametrize(
    "old, new",
    [("local", MergeStrategy.LOCAL), ("remote", MergeStrategy.REMOTE)],
)
async def test_the_lower_case_members_of_beanie_2_still_work_and_warn(
    database, old, new
):
    _, local = await stored_and_local()
    with pytest.warns(DeprecationWarning, match="MergeStrategy"):
        member = getattr(MergeStrategy, old)
    assert member is new
    await local.refresh(merge_strategy=member)
    assert local.title == ("mine" if new is MergeStrategy.LOCAL else "n")
