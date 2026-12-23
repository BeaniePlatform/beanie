from dataclasses import dataclass

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotSavedError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

EXPECTED_HINT = (
    "Insert the document first, or load it from the database, "
    "so that it has an id."
)


class Book(Document):
    pages: int


class Cover(Document):
    thickness: int


class Library(Document):
    title: str
    featured_book: Link[Book]
    covers: list[Link[Cover]] = []


@dataclass
class Kiosk:
    featured_book: Link[Book]


class Branch(Document):
    title: str
    kiosk: Kiosk | None = None


@pytest.fixture
async def db_session():
    async with init(Book, Cover, Library, Branch) as database:
        yield database


async def test_insert_direct_link_to_unsaved_book_raises_error(db_session):
    unsaved_book = Book(pages=200)
    library = Library(title="Central", featured_book=unsaved_book)

    with pytest.raises(DocumentNotSavedError) as exc_info:
        await library.insert(link_rule=WriteRules.DO_NOTHING)

    exc = exc_info.value
    message = str(exc)
    assert "Library" in message
    assert "featured_book" in message
    assert "Book" in message
    assert message != exc.beanie_hint
    assert exc.beanie_hint == EXPECTED_HINT
    assert await Library.find_all().to_list() == []


async def test_insert_unsaved_cover_in_link_list_identifies_covers_field(
    db_session,
):
    saved_book = await Book(pages=150).insert()
    saved_cover = await Cover(thickness=3).insert()
    unsaved_cover = Cover(thickness=5)
    library = Library(
        title="Annex",
        featured_book=saved_book,
        covers=[saved_cover, unsaved_cover],
    )

    with pytest.raises(DocumentNotSavedError) as exc_info:
        await library.insert(link_rule=WriteRules.DO_NOTHING)

    message = str(exc_info.value)
    assert "Library" in message
    assert "covers" in message
    assert "Cover" in message
    assert "featured_book" not in message


async def test_save_direct_link_to_unsaved_book_raises_error(db_session):
    unsaved_book = Book(pages=180)
    library = Library(title="West", featured_book=unsaved_book)

    with pytest.raises(DocumentNotSavedError) as exc_info:
        await library.save(link_rule=WriteRules.DO_NOTHING)

    message = str(exc_info.value)
    assert "Library" in message
    assert "featured_book" in message
    assert "Book" in message


def test_to_ref_on_unsaved_book_raises_error():
    unsaved_book = Book(pages=99)

    with pytest.raises(DocumentNotSavedError) as exc_info:
        unsaved_book.to_ref()

    exc = exc_info.value
    assert "Book" in str(exc)
    assert exc.beanie_hint == EXPECTED_HINT


async def test_insert_unsaved_book_in_embedded_dataclass_reports_nested_path(
    db_session,
):
    unsaved_book = Book(pages=120)
    branch = Branch(title="South", kiosk=Kiosk(featured_book=unsaved_book))

    with pytest.raises(DocumentNotSavedError) as exc_info:
        await branch.insert(link_rule=WriteRules.DO_NOTHING)

    exc = exc_info.value
    message = str(exc)
    assert "Branch" in message
    assert "kiosk.featured_book" in message
    assert "Book" in message
    assert exc.beanie_hint == EXPECTED_HINT
    assert await Branch.find_all().to_list() == []


async def test_insert_saved_targets_in_embedded_dataclass_succeeds(
    db_session,
):
    saved_book = await Book(pages=100).insert()
    branch = Branch(
        title="Main",
        kiosk=Kiosk(featured_book=saved_book),
    )

    await branch.insert(link_rule=WriteRules.DO_NOTHING)

    stored = await Branch.find_all().to_list()
    assert len(stored) == 1
    assert stored[0].id == branch.id
