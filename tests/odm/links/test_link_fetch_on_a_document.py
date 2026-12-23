"""Loading links on a document you already have: `fetch_link(field)` loads one
link field, `fetch_all_links()` all of them (one lookup for a saved document);
a link that is a document already is not asked for again; a document that has
no id yet fetches each link by itself; the back links of an unsaved document
stay as they are; a list of links is loaded item by item."""

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class ReadCounter(monitoring.CommandListener):
    """A real command listener of the driver: the reads that go to the
    database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.reads = 0

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == self.database and event.command_name in {
            "find",
            "aggregate",
        }:
            self.reads += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


counter = ReadCounter()
monitoring.register(counter)


class Memo(Document):
    name: str = "plain"


class Owner(Document):
    name: str

    # a back link: the pets that point at this owner
    pets: list[BackLink["Pet"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )
    favorite: BackLink["Pet"] | None = Field(
        default=None, json_schema_extra={"original_field": "owner"}
    )


class Pet(Document):
    name: str
    owner: Link[Owner]


class Trip(Document):
    where: str
    pets: list[Link[Pet]] = Field(default_factory=list)


async def counting(*models):
    async with init(*models, skip_search_indexes=True) as database:
        counter.database = database.name
        counter.reads = 0
        yield database


@pytest.fixture
async def database():
    async for database in counting(Owner, Pet):
        yield database


@pytest.fixture
async def trip_database():
    async for database in counting(Owner, Pet, Trip):
        yield database


@pytest.fixture
async def memo_database():
    async for database in counting(Memo):
        yield database


async def make_pet(owner_name: str = "ann", pet_name: str = "rex") -> Pet:
    owner = await Owner(name=owner_name).insert()
    return await Pet(name=pet_name, owner=owner).insert()


# fetch_all_links


async def test_a_document_without_link_fields_has_nothing_to_fetch(
    memo_database,
):
    memo = await Memo().insert()
    assert Memo.beanie_links.fields in (None, {})
    await memo.fetch_all_links()  # returns, no error
    assert memo.name == "plain"


async def test_fetch_all_links_of_an_unsaved_document_does_not_fail(
    trip_database,
):
    # Nothing was written to the database here, so this only checks that
    # fetching the links of an unsaved document does not fail.
    trip = Trip(where="park", pets=[Pet(name="rex", owner=Owner(name="ann"))])
    await trip.fetch_all_links()


async def test_links_that_are_already_fetched_are_not_asked_for_again_only_the_row_is_read(
    database,
):
    pet = await make_pet()
    loaded = await Pet.find_one(Pet.id == pet.id, fetch_links=True)
    assert isinstance(loaded.owner, Owner)

    counter.reads = 0
    await loaded.fetch_all_links()
    # one read, of the row itself; no link is asked for
    assert counter.reads == 1
    assert loaded.owner.name == "ann"


async def test_all_links_of_a_saved_document_come_from_one_lookup(database):
    pet = await make_pet()
    loaded = await Pet.find_one(Pet.id == pet.id)
    assert isinstance(loaded.owner, Link)
    counter.reads = 0
    await loaded.fetch_all_links()
    assert counter.reads == 1
    assert isinstance(loaded.owner, Owner)
    assert loaded.owner.name == "ann"


async def test_a_document_without_an_id_fetches_each_link_by_itself(database):
    owner = await Owner(name="bob").insert()
    unsaved = Pet(name="new", owner=owner.to_ref())
    assert unsaved.id is None
    assert isinstance(unsaved.owner, Link)
    await unsaved.fetch_all_links()
    assert isinstance(unsaved.owner, Owner)
    assert unsaved.owner.name == "bob"


async def test_a_document_without_an_id_fetches_in_order_inside_a_session(
    database,
):
    owner = await Owner(name="cy").insert()
    unsaved = Pet(name="new", owner=owner.to_ref())
    async with database.client.start_session() as session:
        await unsaved.fetch_all_links(session=session)
    assert isinstance(unsaved.owner, Owner)
    assert unsaved.owner.name == "cy"


async def test_a_list_of_links_is_fetched_and_a_fetched_item_is_kept(
    trip_database,
):
    first = await make_pet("ann", "rex")
    second = await make_pet("bob", "tom")
    trip = await Trip(where="park", pets=[first, second]).insert()
    loaded = await Trip.find_one(Trip.id == trip.id)
    assert all(isinstance(item, Link) for item in loaded.pets)
    await loaded.fetch_all_links()
    assert [pet.name for pet in loaded.pets] == ["rex", "tom"]


async def test_fetch_list_with_some_prefetched(trip_database):
    pets = [await make_pet(f"owner{i}", f"pet{i}") for i in range(10)]

    trip = await Trip(where="park", pets=pets).insert()
    trip = await Trip.get(trip.id, fetch_links=False)
    trip.pets[-1] = await trip.pets[-1].fetch()

    await trip.fetch_all_links()

    for link in trip.pets:
        assert isinstance(link, Pet)

    assert len(trip.pets) == 10

    # test order
    for i in range(10):
        assert trip.pets[i].id == pets[i].id


# back links


async def test_the_back_links_of_an_unsaved_document_stay_as_they_are(
    database,
):
    owner = Owner(name="zed")
    assert owner.id is None
    pets, favorite = owner.pets, owner.favorite
    await owner.fetch_link("pets")
    await owner.fetch_link("favorite")
    assert owner.pets is pets  # nothing stored to look the other side up by
    assert owner.favorite is favorite


async def test_a_back_link_list_finds_the_documents_that_point_here(database):
    pet = await make_pet("dee", "rex")
    other = await Pet(name="tom", owner=pet.owner.to_ref()).insert()
    owner = await Owner.get(pet.owner.id)
    await owner.fetch_link("pets")
    assert sorted(item.name for item in owner.pets) == ["rex", "tom"]
    assert other.id in {item.id for item in owner.pets}


async def test_a_single_back_link_is_set_when_one_is_found_and_kept_when_not(
    database,
):
    owner = await Owner(name="eve").insert()
    before = owner.favorite
    await owner.fetch_link("favorite")
    assert owner.favorite is before  # nothing points here yet
    pet = await Pet(name="rex", owner=owner.to_ref()).insert()
    await owner.fetch_link("favorite")
    assert owner.favorite.id == pet.id


async def test_a_back_link_is_asked_again_every_time(database):
    owner = await Owner(name="fay").insert()
    await owner.fetch_link("pets")
    assert owner.pets == []
    await Pet(name="rex", owner=owner.to_ref()).insert()
    await owner.fetch_link("pets")
    assert [pet.name for pet in owner.pets] == ["rex"]


async def test_fetch_all_links_also_fills_the_back_links(database):
    pet = await make_pet("jo", "rex")
    owner = await Owner.get(pet.owner.id)
    await owner.fetch_all_links()
    assert [item.name for item in owner.pets] == ["rex"]
    assert owner.favorite.id == pet.id


# fetch_link


async def test_one_link_field_is_fetched_by_its_name(database):
    pet = await make_pet("gus", "rex")
    loaded = await Pet.find_one(Pet.id == pet.id)
    await loaded.fetch_link("owner")
    assert isinstance(loaded.owner, Owner)
    assert loaded.owner.name == "gus"


async def test_a_list_of_links_is_fetched_by_the_name_of_its_field(
    trip_database,
):
    first = await make_pet("hal", "rex")
    trip = await Trip(where="park", pets=[first]).insert()
    loaded = await Trip.find_one(Trip.id == trip.id)
    await loaded.fetch_link("pets")
    assert [pet.name for pet in loaded.pets] == ["rex"]


async def test_an_empty_list_is_left_alone_a_plain_or_unknown_name_raises(
    trip_database,
):
    trip = await Trip(where="park").insert()
    await trip.fetch_link("pets")
    assert trip.pets == []
    with pytest.raises(QueryError, match="'where' is not a link field"):
        await trip.fetch_link("where")
    with pytest.raises(QueryError, match="no_such_field"):
        await trip.fetch_link("no_such_field")
    assert trip.where == "park"


async def test_a_fetched_link_is_not_fetched_again(database):
    pet = await make_pet("ivy", "rex")
    loaded = await Pet.find_one(Pet.id == pet.id, fetch_links=True)
    owner = loaded.owner
    await loaded.fetch_link("owner")
    assert loaded.owner is owner
