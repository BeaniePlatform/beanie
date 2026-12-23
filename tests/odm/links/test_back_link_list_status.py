"""A list of back links is a `BackLinkList` (a subclass of `LinkList`). It is
loaded whole or not at all (`NOT_FETCHED` or `FETCHED`, never `PARTIAL`). The
table of the docs page: required and optional list, before the load, a load
that finds documents and a load that finds nothing."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, BackLinkList, Link, LinkStatus
from tests.support.database import init

pytestmark = pytest.mark.contract


class Guest(Document):
    room: Link["Room"] | None = None


class Room(Document):
    guests: list[BackLink[Guest]] = Field(
        default_factory=list, json_schema_extra={"original_field": "room"}
    )


class StrictRoom(Document):
    """No default: an unloaded list holds the placeholder."""

    guests: list[BackLink["StrictGuest"]] = Field(
        json_schema_extra={"original_field": "room"}
    )


class StrictGuest(Document):
    room: Link[StrictRoom] | None = None


class MaybeRoom(Document):
    """The back link list is optional: None until it is loaded."""

    guests: list[BackLink["MaybeGuest"]] | None = Field(
        default=None, json_schema_extra={"original_field": "room"}
    )


class MaybeGuest(Document):
    room: Link[MaybeRoom] | None = None


@pytest.fixture
async def database():
    async with init(Guest, Room) as database:
        yield database


@pytest.fixture
async def database_strict():
    async with init(StrictRoom, StrictGuest) as database:
        yield database


@pytest.fixture
async def database_maybe():
    async with init(MaybeRoom, MaybeGuest) as database:
        yield database


async def test_a_back_link_list_is_all_or_nothing(database):
    room = await Room().insert()
    for _ in range(2):
        await Guest(room=room).insert()
    plain = await Room.get(room.id)
    assert type(plain.guests) is BackLinkList
    assert plain.guests.status is LinkStatus.NOT_FETCHED
    assert plain.guests.fetched_count == 0
    full = await Room.get(room.id, fetch_links=True)
    assert type(full.guests) is BackLinkList
    assert full.guests.status is LinkStatus.FETCHED
    assert full.guests.fetched_count == 2
    assert all(isinstance(g, Guest) for g in full.guests)


async def test_an_empty_back_link_list_says_whether_it_was_fetched(database):
    room = await Room().insert()
    plain = await Room.get(room.id)
    assert plain.guests.status is LinkStatus.NOT_FETCHED
    full = await Room.get(room.id, fetch_links=True)
    assert full.guests == []
    assert full.guests.status is LinkStatus.FETCHED
    await plain.fetch_link("guests")
    assert plain.guests.status is LinkStatus.FETCHED
    assert plain.guests.fetched_count == 0
    copied = full.model_copy(deep=True)
    assert copied.guests.status is LinkStatus.FETCHED


async def test_a_back_link_list_never_reads_partial(database):
    room = await Room().insert()
    await Guest(room=room).insert()
    for fetch in (False, True):
        loaded = await Room.get(room.id, fetch_links=fetch)
        assert loaded.guests.status is not LinkStatus.PARTIAL
    await room.fetch_link("guests")
    assert room.guests.status is LinkStatus.FETCHED


async def test_required_before_the_load_is_the_placeholder(database_strict):
    room = await StrictRoom(guests=[]).insert()
    plain = await StrictRoom.get(room.id)
    assert type(plain.guests) is BackLinkList
    assert plain.guests.status is LinkStatus.NOT_FETCHED


async def load_by(model, room, how):
    if how == "query":
        return await model.get(room.id, fetch_links=True)
    got = await model.get(room.id)
    if how == "fetch_link":
        await got.fetch_link("guests")
    else:
        await got.fetch_all_links()
    return got


@pytest.mark.parametrize("how", ["query", "fetch_link", "fetch_all_links"])
async def test_required_load_finds_someone(database_strict, how):
    room = await StrictRoom(guests=[]).insert()
    await StrictGuest(room=room).insert()
    got = await load_by(StrictRoom, room, how)
    assert type(got.guests) is BackLinkList
    assert got.guests.status is LinkStatus.FETCHED
    assert got.guests.fetched_count == 1


@pytest.mark.parametrize("how", ["query", "fetch_link", "fetch_all_links"])
async def test_required_load_finds_no_one(database_strict, how):
    room = await StrictRoom(guests=[]).insert()
    got = await load_by(StrictRoom, room, how)
    assert type(got.guests) is BackLinkList
    assert got.guests == []
    assert got.guests.status is LinkStatus.FETCHED


async def test_optional_before_the_load_is_none(database_maybe):
    room = await MaybeRoom().insert()
    plain = await MaybeRoom.get(room.id)
    assert plain.guests is None


@pytest.mark.parametrize("how", ["query", "fetch_link", "fetch_all_links"])
async def test_optional_load_finds_someone(database_maybe, how):
    room = await MaybeRoom().insert()
    await MaybeGuest(room=room).insert()
    got = await load_by(MaybeRoom, room, how)
    assert type(got.guests) is BackLinkList
    assert got.guests.status is LinkStatus.FETCHED
    assert got.guests.fetched_count == 1


@pytest.mark.parametrize("how", ["query", "fetch_link", "fetch_all_links"])
async def test_optional_load_finds_no_one_stays_none(database_maybe, how):
    room = await MaybeRoom().insert()
    got = await load_by(MaybeRoom, room, how)
    assert got.guests is None


async def test_an_explicit_empty_optional_list_is_kept(database_maybe):
    room = await MaybeRoom(guests=[]).insert()
    assert type(room.guests) is BackLinkList
    assert room.guests == []


async def test_the_status_never_reads_partial_or_by_hand(database):
    room = await Room().insert()
    guest = await Guest(room=room).insert()
    loaded = await Room.get(room.id, fetch_links=True)
    assert loaded.guests.status is LinkStatus.FETCHED
    loaded.guests.append(BackLink(Guest))
    assert loaded.guests.status is LinkStatus.NOT_FETCHED
    loaded.guests = [guest]
    assert type(loaded.guests) is BackLinkList
    assert loaded.guests.status is LinkStatus.FETCHED


async def test_assigning_an_unfetched_back_link_list_back_keeps_it_unfetched(
    database,
):
    """`room.guests = room.guests` must not change what the list says about
    itself. An empty list that was never fetched stays NOT_FETCHED."""
    stored = await Room().insert()
    room = await Room.get(stored.id)
    assert room is not None
    assert room.guests.status is LinkStatus.NOT_FETCHED
    room.guests = room.guests
    assert room.guests.status is LinkStatus.NOT_FETCHED


def test_a_given_back_link_list_is_loaded_and_a_default_one_is_not(
    database,
):
    given = Room(guests=[])
    assert type(given.guests) is BackLinkList
    assert given.guests.status is LinkStatus.FETCHED
    unloaded = Room()
    assert type(unloaded.guests) is BackLinkList
    assert unloaded.guests.status is LinkStatus.NOT_FETCHED
    assert unloaded.model_fields_set == set()
