"""Every link kind is a valid field type: `Link[T]`, `Link[T] | None`,
`list[Link[T]]`, `list[Link[T]] | None`, and the same four for `BackLink`. The
target may be given as a class or as a name, and the classes may come in any
order inside one `init_beanie` call."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, BackLinkList, Link, LinkList
from tests.support.database import init

pytestmark = pytest.mark.feature

BACK = {"original_field": "home"}


class Lock(Document):
    key: str = ""


class Door(Document):
    direct: Link[Lock]
    optional: Link[Lock] | None = None
    many: list[Link[Lock]] = []
    maybe_many: list[Link[Lock]] | None = None
    by_name: Link["Lock"] | None = None


class Home(Document):
    address: str = ""
    single: BackLink["Person"] = Field(json_schema_extra=BACK)
    maybe_single: BackLink["Person"] | None = Field(
        default=None, json_schema_extra=BACK
    )
    residents: list[BackLink["Person"]] = Field(json_schema_extra=BACK)
    maybe_residents: list[BackLink["Person"]] | None = Field(
        default=None, json_schema_extra=BACK
    )


class Person(Document):
    name: str = ""
    home: Link[Home]


async def test_every_kind_of_link_is_initialized_and_loaded():
    async with init(Person, Door, Home, Lock):
        first = await Lock(key="a").insert()
        second = await Lock(key="b").insert()
        door = await Door(
            direct=first,
            optional=second,
            many=[first, second],
            maybe_many=[second],
            by_name=first,
        ).insert()
        loaded = await Door.get(door.id, fetch_links=True)
        assert loaded.direct.key == "a"
        assert loaded.optional.key == "b"
        assert [lock.key for lock in loaded.many] == ["a", "b"]
        assert isinstance(loaded.many, LinkList)
        assert [lock.key for lock in loaded.maybe_many] == ["b"]
        assert loaded.by_name.key == "a"


async def test_every_kind_of_back_link_is_initialized_and_loaded():
    async with init(Home, Person):
        home = await Home(address="x", single=None, residents=[]).insert()
        await Person(name="Ann", home=home).insert()
        loaded = await Home.get(home.id, fetch_links=True)
        assert loaded.single.name == "Ann"
        assert loaded.maybe_single.name == "Ann"
        assert [person.name for person in loaded.residents] == ["Ann"]
        assert isinstance(loaded.residents, BackLinkList)
        assert [person.name for person in loaded.maybe_residents] == ["Ann"]


async def test_the_order_of_the_classes_in_one_init_does_not_matter():
    async with init(Lock, Door):
        pass
    async with init(Door, Lock):
        pass
