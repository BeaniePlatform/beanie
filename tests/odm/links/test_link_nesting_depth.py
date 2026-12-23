"""How deep the links are loaded: `max_nesting_depth` and
`max_nesting_depths_per_field` of the class are a ceiling, a query can only
lower it with `nesting_depth` and `nesting_depths_per_field`; a cycle of
links ends at the depth; bad values are refused with a hint."""

import pytest
from pydantic import Field, ValidationError

from beanie import Document
from beanie.exceptions import QueryError, UsageError
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Node(Document):
    link: Link["Node"] | None = None

    class Settings:
        max_nesting_depth = 50


class Guest(Document):
    link: Link["Room"]
    name: str

    class Settings:
        max_nesting_depths_per_field = {"link": 0}


class Room(Document):
    back_link: BackLink[Guest] = Field(
        json_schema_extra={"original_field": "link"},
    )
    number: int

    class Settings:
        max_nesting_depths_per_field = {"back_link": 5}


class Category(Document):
    item: Link["Category"] | None = None
    name: str

    class Settings:
        max_nesting_depth = 2


class Author(Document):
    book: Link["Book"]
    name: str

    class Settings:
        max_nesting_depths_per_field = {"book": 2}


class Book(Document):
    author: Link[Author] | None = None
    title: str


class Leaf(Document):
    number: int = 0


class Branch(Document):
    number: int = 0
    leaf: Link[Leaf] | None = None


class Twig(Document):
    number: int = 0
    leaf: Link[Leaf] | None = None


class Stem(Document):
    number: int = 0
    other: Link[Leaf] | None = None


class Crown(Document):
    twig: Link[Twig]
    stem: Link[Stem]


@pytest.fixture
async def node_database():
    async with init(Node) as database:
        yield database


@pytest.fixture
async def room_database():
    async with init(Guest, Room) as database:
        yield database


@pytest.fixture
async def category_database():
    async with init(Category) as database:
        yield database


@pytest.fixture
async def author_database():
    async with init(Author, Book) as database:
        yield database


@pytest.fixture
async def branch_database():
    async with init(Leaf, Branch) as database:
        yield database


@pytest.fixture
async def crown_database():
    async with init(Leaf, Twig, Stem, Crown) as database:
        yield database


async def test_self_nesting_find_parameters(node_database):
    self_linked_doc = Node()
    await self_linked_doc.insert(link_rule=WriteRules.WRITE)
    self_linked_doc.link = self_linked_doc
    await self_linked_doc.save()

    self_linked_doc = await Node.find_one(nesting_depth=4, fetch_links=True)
    assert self_linked_doc.link.link.link.link.id == self_linked_doc.id
    assert isinstance(self_linked_doc.link.link.link.link.link, Link)

    self_linked_doc = await Node.find_one(nesting_depth=0, fetch_links=True)
    assert isinstance(self_linked_doc.link, Link)


async def test_nesting_find_parameters(room_database):
    room = Room(number=1)
    await room.insert()
    guest = Guest(link=room, name="TEST")
    await guest.insert()

    doc = await Room.find_one(
        Room.number == 1,
        fetch_links=True,
        nesting_depths_per_field={"back_link": 2},
    )
    assert doc.back_link.link.id == doc.id
    assert isinstance(doc.back_link.link.back_link, BackLink)


async def test_a_link_to_the_own_class_ends_at_the_ceiling(category_database):
    await Category(item=Category(name="2"), name="1").insert(
        link_rule=WriteRules.WRITE
    )

    res = await Category.find_one(fetch_links=True)
    assert isinstance(res, Category)
    assert res.item is None

    await Category.delete_all()

    await Category(
        item=Category(
            item=Category(item=Category(name="4"), name="3"), name="2"
        ),
        name="1",
    ).insert(link_rule=WriteRules.WRITE)

    res = await Category.find_one(Category.name == "1", fetch_links=True)
    assert isinstance(res, Category)
    assert isinstance(res.item, Category)
    assert isinstance(res.item.item, Category)
    assert isinstance(res.item.item.item, Link)


async def test_a_loop_between_two_classes_ends_at_the_ceiling(author_database):
    await Author(
        book=Book(
            author=Author(book=Book(title="4"), name="3"),
            title="2",
        ),
        name="1",
    ).insert(link_rule=WriteRules.WRITE)
    res = await Author.find_one(Author.name == "1", fetch_links=True)
    assert isinstance(res, Author)
    assert isinstance(res.book, Book)
    assert isinstance(res.book.author, Author)
    assert isinstance(res.book.author.book, Link)

    await Author(book=Book(title="a2"), name="a1").insert(
        link_rule=WriteRules.WRITE
    )
    res = await Author.find_one(Author.name == "a1", fetch_links=True)
    assert isinstance(res, Author)
    assert isinstance(res.book, Book)
    assert res.book.author is None


async def test_an_unknown_name_in_nesting_depths_per_field_is_refused(
    branch_database,
):
    with pytest.raises(QueryError, match="leef") as caught:
        await Branch.find(
            fetch_links=True, nesting_depths_per_field={"leef": 1}
        ).to_list()
    assert "leaf" in str(caught.value)
    assert caught.value.beanie_hint


async def test_the_refusal_of_an_unknown_name_says_the_link_fields(
    branch_database,
):
    with pytest.raises(QueryError) as caught:
        await Branch.find(
            fetch_links=True, nesting_depths_per_field={"nope": 1}
        ).to_list()
    assert str(caught.value).startswith(
        "nesting_depths_per_field names 'nope', which is no link field of Branch"
    )
    assert caught.value.beanie_hint == (
        "Use the names of the link fields: leaf."
    )


async def test_a_known_name_in_nesting_depths_per_field_works(branch_database):
    leaf = await Leaf(number=1).insert()
    await Branch(leaf=leaf).insert()
    found = await Branch.find(
        fetch_links=True, nesting_depths_per_field={"leaf": 0}
    ).to_list()
    assert len(found) == 1
    assert isinstance(found[0].leaf, Link)


@pytest.mark.parametrize("value", [-1, "x"])
async def test_a_bad_nesting_depth_is_refused_with_a_hint(
    branch_database, value
):
    with pytest.raises(UsageError) as caught:
        await Branch.find(fetch_links=True, nesting_depth=value).to_list()
    assert (
        f"nesting_depth= takes a whole number, zero or more, got {value!r}"
        in str(caught.value)
    )
    assert caught.value.beanie_hint == "Pass 0 or a positive whole number."


async def test_a_batch_of_two_classes_takes_the_names_each_class_knows(
    crown_database,
):
    leaf = await Leaf(number=1).insert()
    twig = await Twig(leaf=leaf).insert()
    stem = await Stem(other=leaf).insert()
    crown = await Crown(twig=twig, stem=stem).insert()
    crown = await Crown.get(crown.id)
    links = [crown.twig, crown.stem]
    loaded = await Link.fetch_many(
        links,
        fetch_links=True,
        nesting_depths_per_field={"leaf": 1, "other": 1},
    )
    assert [type(item) for item in loaded] == [Twig, Stem]
    assert isinstance(loaded[0].leaf, Leaf)
    assert isinstance(loaded[1].other, Leaf)
    with pytest.raises(QueryError, match="lef"):
        await Link.fetch_many(
            links, fetch_links=True, nesting_depths_per_field={"lef": 0}
        )


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "3", None])
async def test_a_max_nesting_depth_that_is_not_a_positive_whole_number_is_refused(
    bad,
):
    class BadDepth(Document):
        name: str

        class Settings:
            max_nesting_depth = bad

    with pytest.raises(ValidationError, match="max_nesting_depth"):
        async with init(BadDepth):
            pass


async def test_a_positive_whole_number_max_nesting_depth_is_accepted():
    class GoodDepth(Document):
        name: str

        class Settings:
            max_nesting_depth = 1

    async with init(GoodDepth):
        assert GoodDepth.beanie_model.settings.max_nesting_depth == 1
