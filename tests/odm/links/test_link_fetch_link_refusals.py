"""`fetch_link` of a field that is not a link raises `QueryError` and lists the
link fields (Beanie 2 did nothing and said nothing). A name that is not a
field of the class, and anything that is not text, are refused too. A link
field, a list of links and a `FieldRef` still load."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.unit


class Target(Document):
    number: int = 0


class Owner(Document):
    name: str = ""
    target: Link[Target] | None = None
    targets: list[Link[Target]] = []


class Memo(Document):
    name: str = ""


@pytest.fixture
async def database():
    async with init(Target, Owner) as database:
        yield database


async def test_a_plain_field_is_refused_with_the_link_fields(database):
    owner = Owner(name="a")
    with pytest.raises(QueryError) as caught:
        await owner.fetch_link("name")
    text = str(caught.value)
    assert "'name' is not a link field of Owner" in text
    assert "Link fields of Owner: target, targets" in text
    assert caught.value.beanie_hint == (
        "Use the name of one of the link fields of the class."
    )


async def test_the_refusal_of_a_plain_field_has_the_exact_text(database):
    with pytest.raises(QueryError) as caught:
        await Owner(name="a").fetch_link("name")
    assert str(caught.value) == (
        "'name' is not a link field of Owner, so fetch_link() cannot load "
        "it. Link fields of Owner: target, targets"
    )


async def test_a_class_without_links_says_none():
    async with init(Memo):
        with pytest.raises(QueryError, match="Link fields of Memo: none"):
            await Memo(name="a").fetch_link("name")


async def test_an_unknown_name_keeps_its_own_text(database):
    with pytest.raises(QueryError, match="has no field 'zzz'") as caught:
        await Owner().fetch_link("zzz")
    assert str(caught.value) == (
        "Owner has no field 'zzz', so fetch_link() cannot load it. "
        "Link fields of Owner: target, targets"
    )
    assert caught.value.beanie_hint == (
        "Use the name of one of the link fields of the class."
    )


async def test_a_name_that_is_not_text_is_refused(database):
    with pytest.raises(QueryError) as caught:
        await Owner().fetch_link(5)
    assert str(caught.value) == (
        "fetch_link() takes the name of a field as text, got int (5). "
        'Example: fetch_link("room").'
    )
    assert caught.value.beanie_hint == (
        "Pass the name of a link field as text, for example "
        "fetch_link('room')."
    )


async def test_a_link_field_still_loads(database):
    target = await Target(number=5).insert()
    owner = await Owner(name="a", target=target).insert()
    found = await Owner.get(owner.id)
    await found.fetch_link("target")
    assert found.target.number == 5


async def test_a_field_ref_works_like_the_name(database):
    target = await Target(number=6).insert()
    owner = await Owner(name="a", target=target).insert()
    found = await Owner.get(owner.id)
    await found.fetch_link(Owner.target)
    assert found.target.number == 6


async def test_a_list_of_links_still_loads_and_a_plain_field_lists_it(
    database,
):
    target = await Target(number=1).insert()
    owner = await Owner(name="a", targets=[target]).insert()
    found = await Owner.get(owner.id)
    await found.fetch_link("targets")
    assert found.targets[0].number == 1
    with pytest.raises(
        QueryError, match="Link fields of Owner: target, targets"
    ):
        await found.fetch_link("name")
