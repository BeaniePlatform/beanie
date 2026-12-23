"""rollback() puts the fields back as they were at the last save, also for a
field with an alias, a nested model and a field that was empty. The snapshot
holds database keys and encoded values; rollback sets them on the document as
they were."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class NotePart(BaseModel):
    size: int = 0
    label: str = "in"


class Note(Document):
    name: str = Field(default="a", alias="storedName")
    inner: NotePart = NotePart()
    tags: list[str] = []
    memo: str | None = None
    secret: str = Field(default="s", exclude=True)

    class Settings:
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Note) as database:
        yield database


async def _saved():
    return await Note(
        storedName="first", inner=NotePart(size=1), tags=["t"], secret="kept"
    ).insert()


async def test_a_field_with_an_alias_is_restored(database):
    doc = await _saved()
    doc.name = "second"
    doc.beanie_state.rollback()
    assert doc.name == "first"


async def test_a_nested_model_comes_back_as_a_model(database):
    doc = await _saved()
    doc.inner.size = 5
    doc.inner = NotePart(size=9, label="other")
    doc.beanie_state.rollback()
    assert isinstance(doc.inner, NotePart)
    assert doc.inner.size == 1
    assert doc.inner.label == "in"


async def test_an_edit_inside_the_nested_model_is_undone(database):
    doc = await _saved()
    doc.inner.size = 5
    doc.beanie_state.rollback()
    assert doc.inner.size == 1


async def test_a_list_is_restored(database):
    doc = await _saved()
    doc.tags.append("u")
    doc.beanie_state.rollback()
    assert doc.tags == ["t"]


async def test_a_field_that_was_empty_goes_back_to_empty(database):
    doc = await _saved()
    assert doc.memo is None
    doc.memo = "now set"
    doc.beanie_state.rollback()
    assert doc.memo is None


async def test_the_id_stays_and_the_document_is_not_changed_after(database):
    doc = await _saved()
    doc_id = doc.id
    doc.name = "second"
    doc.inner.size = 7
    doc.beanie_state.rollback()
    assert doc.id == doc_id
    assert doc.beanie_state.is_changed is False


async def test_a_field_that_is_not_stored_is_left_alone(database):
    doc = await _saved()
    doc.secret = "changed"
    doc.name = "second"
    doc.beanie_state.rollback()
    assert doc.name == "first"
    assert doc.secret == "changed"


async def test_nothing_to_roll_back_changes_nothing(database):
    doc = await _saved()
    doc.beanie_state.rollback()
    assert doc.name == "first"
    assert doc.inner.size == 1
