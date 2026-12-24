"""`restore()` of an unsaved document raises `DocumentNotSavedError` with the
same message and hint pattern as `delete()`, before any hook runs."""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Restore, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import BeanieError, DocumentNotSavedError
from beanie.fields import Indexed, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.contract

CALLS: list[str] = []


class SoftNote(Document):
    name: str = ""

    @before_event(Restore)
    def b_restore(self) -> None:
        CALLS.append(f"before Restore {self.name}")

    @after_event(Restore)
    def a_restore(self) -> None:
        CALLS.append(f"after Restore {self.name}")

    class Settings:
        use_soft_delete = True


class SoftOwner(Document):
    name: str = ""
    child: Link[SoftNote] | None = None

    @before_event(Restore)
    def b_restore(self) -> None:
        CALLS.append(f"before Restore {self.name}")

    @after_event(Restore)
    def a_restore(self) -> None:
        CALLS.append(f"after Restore {self.name}")

    class Settings:
        use_soft_delete = True


class UniqueSoftNote(Document):
    code: Annotated[str, Indexed(unique=True)]

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(SoftNote, SoftOwner, UniqueSoftNote) as database:
        CALLS.clear()
        yield database
    CALLS.clear()


async def test_restore_of_an_unsaved_document_raises_document_not_saved_error(
    database,
):
    note = SoftNote(name="draft")
    with pytest.raises(DocumentNotSavedError) as caught:
        await note.restore()
    assert isinstance(caught.value, BeanieError)
    assert "cannot restore unsaved SoftNote via restore()" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Call insert() or save() first before calling restore()."
    )
    assert CALLS == []


async def test_restore_of_an_unsaved_document_with_bulk_writer_raises(
    database,
):
    async with BulkWriter() as writer:
        with pytest.raises(DocumentNotSavedError) as caught:
            await SoftNote(name="draft").restore(bulk_writer=writer)
    assert (
        caught.value.beanie_hint
        == "Call insert() or save() first before calling restore()."
    )
    assert CALLS == []


async def test_restore_of_an_unsaved_document_with_restore_links_raises(
    database,
):
    child = await SoftNote(name="child").insert()
    await child.delete()
    CALLS.clear()

    owner = SoftOwner(name="draft", child=child)
    with pytest.raises(DocumentNotSavedError) as caught:
        await owner.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert isinstance(caught.value, BeanieError)
    assert "cannot restore unsaved SoftOwner via restore()" in str(caught.value)
    assert (
        caught.value.beanie_hint
        == "Call insert() or save() first before calling restore()."
    )
    assert CALLS == []
    assert await SoftNote.get(child.id) is None
    stored_child = await SoftNote.get(child.id, with_deleted=True)
    assert stored_child is not None
    assert stored_child.is_deleted()


async def test_restore_after_failed_insert_with_client_id_raises(database):
    await UniqueSoftNote(code="taken").insert()
    failed = UniqueSoftNote(code="taken")
    with pytest.raises(DuplicateKeyError):
        await failed.insert()
    assert failed.id is not None

    with pytest.raises(DocumentNotSavedError) as caught:
        await failed.restore()
    assert "cannot restore unsaved UniqueSoftNote via restore()" in str(
        caught.value
    )
    assert (
        caught.value.beanie_hint
        == "Call insert() or save() first before calling restore()."
    )
