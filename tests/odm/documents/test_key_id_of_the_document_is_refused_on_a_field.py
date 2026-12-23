"""The key `_id` is the id of the document. A field other than `id` that is
stored under it, or read from it, is refused when the class is made, with one
error that names the key and says what to do."""

import pytest
from pydantic import AliasChoices, Field

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

HINT = (
    'Declare the id as `id: int = Field(alias="_id")`, '
    "or give the field another name."
)


class NumberedNote(Document):
    id: int = Field(alias="_id")
    text: str = ""


def test_a_field_stored_under_the_key_id_of_the_document_is_refused():
    with pytest.raises(ModelError) as caught:

        class Ticket(Document):
            number: int = Field(alias="_id")

    assert str(caught.value) == (
        "Ticket: the field 'number' uses the key '_id', which is the id of "
        "the document"
    )
    assert caught.value.beanie_hint == HINT
    assert caught.value.beanie_code == "model"


def test_a_field_read_from_the_key_id_of_the_document_is_refused():
    with pytest.raises(ModelError) as caught:

        class Receipt(Document):
            number: int = Field(validation_alias="_id")

    assert str(caught.value) == (
        "Receipt: the field 'number' uses the key '_id', which is the id of "
        "the document"
    )
    assert caught.value.beanie_hint == HINT


def test_a_choice_of_keys_with_the_key_id_of_the_document_is_refused():
    with pytest.raises(ModelError) as caught:

        class Voucher(Document):
            number: int = Field(validation_alias=AliasChoices("no", "_id"))

    assert str(caught.value) == (
        "Voucher: the field 'number' uses the key '_id', which is the id of "
        "the document"
    )


async def test_the_id_declared_with_the_key_is_fine():
    async with init(NumberedNote):
        await NumberedNote(id=4, text="a").insert()

        found = await NumberedNote.get(4)

    assert found is not None
    assert (found.id, found.text) == (4, "a")
