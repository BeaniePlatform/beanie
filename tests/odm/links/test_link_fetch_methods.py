"""`fetch`, `fetch_one`, `fetch_many` and `fetch_list` of a `Link` on a real
database: the target document (the child class for a family), the link itself
when the target is gone or soft deleted, one read for each class, the order of
the input kept, loaded documents left as they are."""

import pytest
from bson import DBRef, ObjectId
from pydantic import Field
from pymongo import monitoring

from beanie import Document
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


class Kid(Document):
    age: int = 0


class Stranger(Document):
    age: int = 0


class Pet(Document):
    name: str = ""
    owner: Link["Master"] | None = None


class Master(Document):
    name: str = ""
    kid: Link[Kid] | None = None
    pets: list[BackLink[Pet]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class Beast(Document):
    class Settings:
        is_root = True


class Cat(Beast):
    lives: int = 9


class Memo(Document):
    number: int = 0

    class Settings:
        use_soft_delete = True


async def counting(*models):
    async with init(*models) as database:
        counter.database = database.name
        counter.reads = 0
        yield counter


@pytest.fixture
async def kid_reads():
    async for reads in counting(Kid):
        yield reads


@pytest.fixture
async def kid_and_stranger_reads():
    async for reads in counting(Kid, Stranger):
        yield reads


@pytest.fixture
async def master_reads():
    async for reads in counting(Kid, Pet, Master):
        yield reads


@pytest.fixture
async def beast_reads():
    async for reads in counting(Beast, Cat):
        yield reads


@pytest.fixture
async def memo_reads():
    async for reads in counting(Memo):
        yield reads


def link_to(document, cls=None):
    return Link(document.to_ref(), cls or type(document))


def gone_kid():
    return Link(DBRef("Kid", ObjectId()), Kid)


# fetch


async def test_fetch_gives_the_document(kid_reads):
    kid = await Kid(age=4).insert()
    result = await link_to(kid).fetch()
    assert isinstance(result, Kid)
    assert result.id == kid.id
    assert result.age == 4


async def test_fetch_of_a_missing_target_gives_the_link_itself(kid_reads):
    link = gone_kid()
    assert await link.fetch() is link


async def test_fetch_gives_the_child_class(beast_reads):
    cat = await Cat(lives=7).insert()
    result = await link_to(cat, Beast).fetch()
    assert type(result) is Cat
    assert result.lives == 7


async def test_fetch_with_fetch_links_fetches_nested_links(master_reads):
    kid = await Kid(age=1).insert()
    master = await Master(name="m", kid=kid).insert()
    pet = await Pet(name="p", owner=master).insert()
    fetched = await link_to(pet).fetch(fetch_links=True)
    assert isinstance(fetched, Pet)
    assert isinstance(fetched.owner, Master)
    assert isinstance(fetched.owner.kid, Kid)
    plain = await link_to(pet).fetch()
    assert isinstance(plain.owner, Link)


async def test_fetch_one_is_fetch(kid_reads):
    kid = await Kid(age=2).insert()
    link = link_to(kid)
    one = await Link.fetch_one(link)
    assert isinstance(one, Kid)
    assert one.id == kid.id
    gone = gone_kid()
    assert await Link.fetch_one(gone) is gone


async def test_a_soft_deleted_target_counts_as_gone(memo_reads):
    kept = await Memo(number=1).insert()
    removed = await Memo(number=2).insert()
    await removed.delete()
    kept_link, removed_link = link_to(kept), link_to(removed)
    assert isinstance(await kept_link.fetch(), Memo)
    assert await removed_link.fetch() is removed_link
    many = await Link.fetch_many([kept_link, removed_link])
    assert [type(item) for item in many] == [Memo, Link]
    listed = await Link.fetch_list([kept_link, removed_link])
    assert [type(item) for item in listed] == [Memo, Link]
    assert listed[1] is removed_link


# fetch_many


async def test_fetch_many_keeps_order_and_duplicates(kid_reads):
    kids = [await Kid(age=i).insert() for i in range(5)]
    links = [link_to(kids[i]) for i in (3, 0, 3, 4, 1)]
    result = await Link.fetch_many(links)
    assert [item.age for item in result] == [3, 0, 3, 4, 1]
    assert await Link.fetch_many([]) == []


async def test_fetch_many_with_mixed_classes_asks_once_per_class(
    kid_and_stranger_reads,
):
    kids = [await Kid(age=i).insert() for i in range(30)]
    strangers = [await Stranger(age=i).insert() for i in range(3)]
    links = [link_to(kid) for kid in kids]
    links.insert(5, link_to(strangers[0]))
    links.append(link_to(strangers[2]))
    counter.reads = 0
    result = await Link.fetch_many(links)
    assert counter.reads == 2
    assert len(result) == 32
    assert isinstance(result[5], Stranger)
    assert isinstance(result[-1], Stranger)
    assert result[-1].age == 2
    assert [item.age for item in result[:5]] == [0, 1, 2, 3, 4]
    assert [item.age for item in result[6:9]] == [5, 6, 7]


async def test_fetch_many_returns_a_gone_link_as_it_is(kid_reads):
    kid = await Kid(age=1).insert()
    gone = gone_kid()
    result = await Link.fetch_many([link_to(kid), gone])
    assert isinstance(result[0], Kid)
    assert result[1] is gone


# fetch_list


async def test_fetch_list_one_query_and_loaded_ones_stay(kid_reads):
    kids = [await Kid(age=i).insert() for i in range(6)]
    loaded = kids[0]
    mixed = [loaded] + [link_to(kid) for kid in kids[1:]]
    counter.reads = 0
    result = await Link.fetch_list(mixed)
    assert counter.reads == 1
    assert result[0] is loaded
    assert [item.age for item in result] == [0, 1, 2, 3, 4, 5]
    assert all(isinstance(item, Kid) for item in result)


async def test_fetch_list_with_only_loaded_documents_asks_nothing(kid_reads):
    kid = await Kid(age=1).insert()
    counter.reads = 0
    assert await Link.fetch_list([kid]) == [kid]
    assert counter.reads == 0
    assert await Link.fetch_list([]) == []


async def test_fetch_list_with_two_classes_asks_once_per_class(
    kid_and_stranger_reads,
):
    kid = await Kid(age=1).insert()
    stranger = await Stranger(age=2).insert()
    counter.reads = 0
    result = await Link.fetch_list([link_to(stranger), link_to(kid)])
    assert counter.reads == 2
    assert isinstance(result[0], Stranger)
    assert isinstance(result[1], Kid)


async def test_fetch_list_of_a_repeated_link_gives_equal_separate_documents(
    kid_reads,
):
    kid = await Kid(age=1).insert()
    link = link_to(kid)
    result = await Link.fetch_list([link, link_to(kid), link])
    assert len(result) == 3
    assert [item.id for item in result] == [kid.id] * 3
    assert all(isinstance(item, Kid) for item in result)
    assert result[0] == result[1] == result[2]
    assert result[0] is not result[1]
    assert result[0] is not result[2]
    assert result[1] is not result[2]
    result[0].age = 9
    assert [item.age for item in result] == [9, 1, 1]


async def test_fetch_many_of_a_repeated_link_gives_equal_separate_documents(
    kid_reads,
):
    kids = [await Kid(age=i).insert() for i in range(3)]
    links = [link_to(kids[i]) for i in (2, 0, 2, 1, 2)]
    result = await Link.fetch_many(links)
    assert [item.age for item in result] == [2, 0, 2, 1, 2]
    assert result[0] == result[2] == result[4]
    assert len({id(item) for item in result}) == 5
    result[2].age = 9
    assert [item.age for item in result] == [2, 0, 9, 1, 2]


async def test_a_repeated_link_with_fetch_links_gives_equal_separate_documents(
    master_reads,
):
    kid = await Kid(age=1).insert()
    master = await Master(name="m", kid=kid).insert()
    link = link_to(master)
    for call in (Link.fetch_many, Link.fetch_list):
        result = await call([link, link], fetch_links=True)
        assert result[0] == result[1]
        assert result[0] is not result[1]
        assert result[0].kid is not result[1].kid


async def test_a_repeated_target_next_to_a_gone_one_keeps_every_place(
    kid_reads,
):
    kid = await Kid(age=1).insert()
    gone = gone_kid()
    result = await Link.fetch_list([link_to(kid), gone, link_to(kid)])
    assert [type(item) for item in result] == [Kid, Link, Kid]
    assert result[1] is gone
    assert result[0] == result[2]
    assert result[0] is not result[2]


async def test_fetch_list_link_and_document_with_the_same_id(
    kid_and_stranger_reads,
):
    kid = await Kid(age=1).insert()
    loaded = await Kid.get(kid.id)
    result = await Link.fetch_list([loaded, link_to(kid)])
    assert len(result) == 2
    assert result[0] is loaded
    assert result[1] is not loaded
    assert isinstance(result[1], Kid)
    stranger = Stranger(id=kid.id, age=5)
    both = await Link.fetch_list([stranger, link_to(kid), stranger])
    assert [type(item) for item in both] == [Stranger, Kid, Stranger]


async def test_fetch_list_with_fetch_links(master_reads):
    kid = await Kid(age=1).insert()
    master = await Master(name="m", kid=kid).insert()
    await Pet(name="p", owner=master).insert()
    link = link_to(master)
    result = await Link.fetch_list([link], fetch_links=True)
    assert isinstance(result[0], Master)
    assert isinstance(result[0].kid, Kid)
    plain = await Link.fetch_list([link])
    assert isinstance(plain[0].kid, Link)


async def test_fetch_list_keeps_a_gone_link_in_its_place(kid_reads):
    kid = await Kid(age=1).insert()
    gone = gone_kid()
    result = await Link.fetch_list([gone, link_to(kid)])
    assert result[0] is gone
    assert isinstance(result[1], Kid)


async def test_fetch_list_accepts_mixed_model_classes(kid_and_stranger_reads):
    kid = await Kid(age=1).insert()
    stranger = await Stranger(age=2).insert()
    gone = Kid.link_from_id(ObjectId())

    result = await Link.fetch_list(
        [Link(stranger.to_ref(), Stranger)] + [Link(kid.to_ref(), Kid), gone]
    )

    assert isinstance(result[0], Stranger)
    assert result[0].id == stranger.id
    assert isinstance(result[1], Kid)
    assert result[1].id == kid.id
    assert result[2] is gone
