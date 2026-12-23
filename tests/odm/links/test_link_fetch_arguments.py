"""The four fetch methods of `Link` (`fetch`, `fetch_one`, `fetch_many`,
`fetch_list`) take the same arguments by name: `fetch_links`, `session`,
`with_deleted`, `nesting_depth` and `nesting_depths_per_field`. The link or the
links go first by position, the options only by name. `fetch_one(link, ...)`
is `link.fetch(...)` called on the class. Every statement is checked by a
call, not by reading a signature."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.contract

NAMED = {
    "fetch_links": True,
    "session": None,
    "with_deleted": True,
    "nesting_depth": 1,
    "nesting_depths_per_field": {"child": 0},
}


class Child(Document):
    age: int = 0
    note: str = ""


class Parent(Document):
    child: Link[Child] | None = None


class Grand(Document):
    parent: Link[Parent]


@pytest.fixture
async def database():
    async with init(Child, Parent, Grand) as database:
        yield database


async def grand_link():
    child = await Child(age=1).insert()
    parent = await Parent(child=child).insert()
    grand = await Grand(parent=parent).insert()
    loaded = await Grand.get(grand.id)
    return loaded.parent


def call(method, link, *positional, **named):
    """The coroutine of one of the four methods for one link."""
    if method == "fetch":
        return link.fetch(*positional, **named)
    if method == "fetch_one":
        return Link.fetch_one(link, *positional, **named)
    if method == "fetch_many":
        return Link.fetch_many([link], *positional, **named)
    return Link.fetch_list([link], *positional, **named)


METHODS = ["fetch", "fetch_one", "fetch_many", "fetch_list"]


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("name", sorted(NAMED))
async def test_every_method_takes_every_named_argument(database, method, name):
    link = await grand_link()
    assert await call(method, link, **{name: NAMED[name]})


@pytest.mark.parametrize("method", METHODS)
async def test_every_method_takes_all_named_arguments_together(
    database, method
):
    link = await grand_link()
    assert await call(method, link, **NAMED)


@pytest.mark.parametrize("method", METHODS)
async def test_a_wrong_name_is_refused(database, method):
    link = await grand_link()
    with pytest.raises(TypeError, match="unexpected keyword argument 'bogus'"):
        await call(method, link, bogus=1)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("name", sorted(NAMED))
async def test_an_option_by_position_is_refused(database, method, name):
    link = await grand_link()
    with pytest.raises(TypeError, match="positional argument"):
        await call(method, link, NAMED[name])


async def test_fetch_many_refuses_an_option_by_position_with_the_count(
    database,
):
    link = await grand_link()
    with pytest.raises(
        TypeError,
        match=r"Link\.fetch_many\(\) takes 2 positional arguments but 3 were given",
    ):
        await Link.fetch_many([link], True)


async def test_fetch_one_takes_fetch_links(database):
    link = await grand_link()
    loaded = await Link.fetch_one(link, fetch_links=True)
    assert isinstance(loaded, Parent)
    assert isinstance(loaded.child, Child)


async def test_fetch_one_is_fetch(database):
    link = await grand_link()
    first = await Link.fetch_one(link, fetch_links=True)
    second = await link.fetch(fetch_links=True)
    assert first.id == second.id
    assert isinstance(first.child, Child)
    assert isinstance(second.child, Child)


async def test_fetch_many_takes_fetch_links(database):
    link = await grand_link()
    plain = await Link.fetch_many([link])
    assert isinstance(plain[0].child, Link)
    deep = await Link.fetch_many([link], fetch_links=True)
    assert isinstance(deep[0].child, Child)


async def test_nesting_depth_is_passed_on(database):
    link = await grand_link()
    shallow = await link.fetch(fetch_links=True, nesting_depth=0)
    assert isinstance(shallow, Parent)
    assert isinstance(shallow.child, Link)
    deep = await link.fetch(fetch_links=True)
    assert isinstance(deep.child, Child)


async def test_nesting_depths_per_field_is_passed_on(database):
    link = await grand_link()
    loaded = await Link.fetch_list(
        [link], fetch_links=True, nesting_depths_per_field={"child": 0}
    )
    assert isinstance(loaded[0], Parent)
    assert isinstance(loaded[0].child, Link)


async def test_the_other_names_work_on_fetch_one_and_fetch_many(database):
    link = await grand_link()
    for coroutine in (
        Link.fetch_one(link, with_deleted=True, session=None),
        Link.fetch_many([link], with_deleted=True, session=None),
    ):
        assert await coroutine
