"""What happens to a link field when the document is put back to the stored
row (`refresh()`, `update()`, `rollback()`): a fetched link stays fetched when
the stored row points to the same document, a stored link that points
elsewhere is taken, a list keeps the fetched items that are still stored.
Frozen and excluded link fields are handled by the same rule."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Author(Document):
    name: str = ""


class Book(Document):
    title: str = ""
    author: Link[Author] | None = None
    coauthors: list[Link[Author]] = Field(default_factory=list)

    class Settings:
        use_state_management = True


class PinnedBook(Document):
    title: str = ""
    frozen_author: Link[Author] | None = Field(default=None, frozen=True)
    hidden_author: Link[Author] | None = Field(default=None, exclude=True)

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Author, Book, PinnedBook) as database:
        yield database


async def make_book():
    first = await Author(name="first").insert()
    second = await Author(name="second").insert()
    third = await Author(name="third").insert()
    book = await Book(
        title="o", author=first, coauthors=[first, second]
    ).insert(link_rule=WriteRules.WRITE)
    return book, first, second, third


async def fetched(book_id):
    return await Book.get(book_id, fetch_links=True)


async def push_outside(book, author):
    await Book.get_pymongo_collection().update_one(
        {"_id": book.id}, {"$push": {"coauthors": author.to_ref()}}
    )


async def point_outside(book, author):
    await Book.get_pymongo_collection().update_one(
        {"_id": book.id}, {"$set": {"author": author.to_ref()}}
    )


async def by_refresh(book):
    await book.refresh()


async def by_update(book):
    await book.update({"$set": {"title": "o2"}})


WAYS = [by_refresh, by_update]


@pytest.mark.parametrize("way", WAYS)
async def test_a_fetched_single_link_stays_fetched_when_it_points_to_the_same_document(
    database, way
):
    book, *_ = await make_book()
    local = await fetched(book.id)
    assert isinstance(local.author, Author)
    await way(local)
    assert isinstance(local.author, Author)
    assert local.author.name == "first"


@pytest.mark.parametrize("way", WAYS)
async def test_a_single_link_that_points_elsewhere_takes_the_stored_value(
    database, way
):
    book, _first, _second, third = await make_book()
    local = await fetched(book.id)
    await point_outside(book, third)
    await way(local)
    assert isinstance(local.author, Link)
    assert local.author.ref.id == third.id


@pytest.mark.parametrize("way", WAYS)
async def test_a_fetched_list_keeps_its_fetched_items_when_one_is_added(
    database, way
):
    book, _first, _second, third = await make_book()
    local = await fetched(book.id)
    await push_outside(book, third)
    await way(local)
    assert len(local.coauthors) == 3
    assert [isinstance(item, Author) for item in local.coauthors] == [
        True,
        True,
        False,
    ]
    assert isinstance(local.coauthors[2], Link)
    assert local.coauthors[2].ref.id == third.id


@pytest.mark.parametrize("way", WAYS)
async def test_an_unchanged_fetched_list_stays_as_it_is(database, way):
    book, *_ = await make_book()
    local = await fetched(book.id)
    before = list(local.coauthors)
    await way(local)
    assert all(isinstance(item, Author) for item in local.coauthors)
    assert [item.id for item in local.coauthors] == [
        item.id for item in before
    ]


async def loaded_pinned():
    first = await Author(name="first").insert()
    second = await Author(name="second").insert()
    book = await PinnedBook(title="o", frozen_author=first).insert(
        link_rule=WriteRules.WRITE
    )
    local = await PinnedBook.get(book.id, fetch_links=True)
    assert isinstance(local, PinnedBook)
    return local, first, second


async def test_rollback_with_a_frozen_link_field(database):
    local, _, _ = await loaded_pinned()
    local.title = "local"
    local.beanie_state.rollback()
    assert local.title == "o"
    assert isinstance(local.frozen_author, Author)


async def test_refresh_with_a_frozen_link_field(database):
    local, _, _ = await loaded_pinned()
    await PinnedBook.get_pymongo_collection().update_one(
        {"_id": local.id}, {"$set": {"title": "out"}}
    )
    await local.refresh()
    assert local.title == "out"
    assert isinstance(local.frozen_author, Author)


async def test_rollback_leaves_an_excluded_link_field_as_it_is(database):
    local, _, second = await loaded_pinned()
    local.title = "local"
    local.hidden_author = second  # type: ignore[assignment]
    local.beanie_state.rollback()
    assert local.title == "o"
    assert isinstance(local.hidden_author, Author)
    assert local.hidden_author.name == "second"


async def two_book_copies(*, fetch=False, **fields):
    stored = await Book(**fields).insert()
    local = await Book.get(stored.id, fetch_links=fetch)
    return stored, local


async def test_a_stored_link_replaces_an_unfetched_local_link(database):
    first = await Author(name="first").insert()
    second = await Author(name="second").insert()
    stored, local = await two_book_copies(author=first.to_ref())
    stored.author = Link(second.to_ref(), Author)
    await stored.save()
    await local.refresh()
    assert isinstance(local.author, Link)
    assert local.author.ref.id == second.id
    assert local.beanie_state.is_changed is False


async def test_a_fetched_link_of_the_same_document_stays_fetched(database):
    author = await Author(name="kept").insert()
    _, local = await two_book_copies(
        fetch=True, author=Link(author.to_ref(), Author)
    )
    assert isinstance(local.author, Author)
    kept = local.author
    await local.refresh()
    assert local.author is kept
    assert local.beanie_state.is_changed is False


async def test_a_fetched_link_to_another_document_becomes_the_stored_one(
    database,
):
    first = await Author(name="first").insert()
    second = await Author(name="second").insert()
    stored, local = await two_book_copies(
        fetch=True, author=Link(first.to_ref(), Author)
    )
    stored.author = Link(second.to_ref(), Author)
    await stored.save()
    await local.refresh()
    assert isinstance(local.author, Link)
    assert local.author.ref.id == second.id


async def test_a_stored_none_or_empty_list_clears_the_links(database):
    author = await Author().insert()
    stored, local = await two_book_copies(
        fetch=True,
        author=Link(author.to_ref(), Author),
        coauthors=[Link(author.to_ref(), Author)],
    )
    assert isinstance(local.author, Author)
    assert len(local.coauthors) == 1
    await Book.get_pymongo_collection().update_one(
        {"_id": stored.id}, {"$set": {"author": None, "coauthors": []}}
    )
    await local.refresh()
    assert local.author is None
    assert local.coauthors == []
    assert local.beanie_state.is_changed is False


async def test_a_list_of_links_takes_the_stored_list(database):
    first = await Author(name="first").insert()
    second = await Author(name="second").insert()
    stored, local = await two_book_copies(
        coauthors=[Link(first.to_ref(), Author)]
    )
    stored.coauthors = [
        Link(first.to_ref(), Author),
        Link(second.to_ref(), Author),
    ]
    await stored.save()
    await local.refresh()
    assert [item.ref.id for item in local.coauthors] == [first.id, second.id]


async def test_a_local_link_to_a_document_that_is_not_saved_is_replaced(
    database,
):
    author = await Author(name="stored").insert()
    _, local = await two_book_copies(
        author=Link(author.to_ref(), Author),
        coauthors=[Link(author.to_ref(), Author)],
    )
    local.author = Author(name="not saved")
    local.coauthors = [Author(name="not saved")]
    await local.refresh()
    assert isinstance(local.author, Link)
    assert local.author.ref.id == author.id
    assert [item.ref.id for item in local.coauthors] == [author.id]
    assert local.beanie_state.is_changed is False
