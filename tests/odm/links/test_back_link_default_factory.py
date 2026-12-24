"""Regression tests for BackLink fields declared with default_factory=list /
default=None (static type checker ergonomics without breaking NOT_FETCHED)."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, BackLinkList, Link, LinkStatus
from tests.support.database import init

pytestmark = pytest.mark.contract


class Home(Document):
    address: str
    residents: list[BackLink["Person"]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "home"},
    )
    spouse: BackLink["Person"] | None = Field(
        default=None,
        json_schema_extra={"original_field": "spouse"},
    )


class Person(Document):
    name: str
    home: Link[Home]
    spouse: Link[Home] | None = None


@pytest.fixture
async def database():
    async with init(Home, Person) as database:
        yield database


async def test_back_link_default_factory_status_before_and_after_fetch(
    database,
) -> None:
    home = Home(address="123 Main")
    assert isinstance(home.residents, BackLinkList)
    assert home.residents.status is LinkStatus.NOT_FETCHED
    assert home.spouse is None

    await home.insert()
    ann = await Person(name="Ann", home=home, spouse=home).insert()
    bob = await Person(name="Bob", home=home).insert()

    plain = await Home.get(home.id)
    assert plain is not None
    assert isinstance(plain.residents, BackLinkList)
    assert plain.residents.status is LinkStatus.NOT_FETCHED
    assert plain.residents.fetched_count == 0
    assert plain.spouse is None

    fetched = await Home.get(home.id, fetch_links=True)
    assert fetched is not None
    assert isinstance(fetched.residents, BackLinkList)
    assert fetched.residents.status is LinkStatus.FETCHED
    assert fetched.residents.fetched_count == 2
    assert {
        p.name for p in fetched.residents if isinstance(p, Person)
    } == {ann.name, bob.name}
    assert isinstance(fetched.spouse, Person)
    assert fetched.spouse.name == ann.name

    await plain.fetch_link("residents")
    assert plain.residents.status is LinkStatus.FETCHED
    assert plain.residents.fetched_count == 2
    await plain.fetch_link("spouse")
    assert isinstance(plain.spouse, Person)
    assert plain.spouse.name == ann.name


async def test_back_link_default_factory_empty_fetch_marks_fetched(
    database,
) -> None:
    home = await Home(address="456 Oak").insert()

    plain = await Home.get(home.id)
    assert plain is not None
    assert isinstance(plain.residents, BackLinkList)
    assert plain.residents.status is LinkStatus.NOT_FETCHED
    assert plain.spouse is None

    fetched = await Home.get(home.id, fetch_links=True)
    assert fetched is not None
    assert isinstance(fetched.residents, BackLinkList)
    assert fetched.residents == []
    assert fetched.residents.status is LinkStatus.FETCHED
    assert fetched.spouse is None
