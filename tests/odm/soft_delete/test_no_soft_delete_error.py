"""One condition, one text: `restore()` on a class without soft delete says
the same thing through the document form and through the query form (row
D25)."""

import pytest

from beanie import Document
from beanie.exceptions import SoftDeleteNotEnabledError
from tests.support.database import init

pytestmark = pytest.mark.contract


class PlainNote(Document):
    text: str = ""


@pytest.fixture
async def database():
    async with init(PlainNote) as database:
        yield database


async def test_the_document_and_the_query_form_give_one_text_and_hint(
    database,
):
    note = await PlainNote(text="a").insert()
    with pytest.raises(SoftDeleteNotEnabledError) as from_document:
        await note.restore()
    with pytest.raises(SoftDeleteNotEnabledError) as from_query:
        await PlainNote.find(PlainNote.text == "a").restore()
    assert str(from_document.value) == (
        "PlainNote.restore(): this class does not use soft delete, so there "
        "is nothing to restore. Set Settings.use_soft_delete = True on the "
        "class."
    )
    assert str(from_query.value) == str(from_document.value)
    assert from_document.value.beanie_hint == (
        "Set use_soft_delete = True in the Settings of the class."
    )
    assert from_query.value.beanie_hint == from_document.value.beanie_hint
