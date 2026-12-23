"""docs/odm/init.md "Choose the models": a document class that `init_beanie`
has not set up can be built, validated and dumped; the error
`CollectionNotInitializedError` comes at the first call that needs the
settings or the collection."""

import pytest
from pydantic import ValidationError

from beanie import Document, init_beanie
from beanie.exceptions import CollectionNotInitializedError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Parcel(Document):
    weight: int


class Letter(Document):
    sender: str


def test_a_document_can_be_built_before_init():
    assert Parcel(weight=1).weight == 1


def test_model_validate_works_before_init():
    assert Parcel.model_validate({"weight": 2}).weight == 2


def test_a_validation_error_is_raised_on_construction_before_init():
    with pytest.raises(ValidationError):
        Parcel(weight="heavy")


def test_plain_reads_of_a_document_before_init_work():
    parcel = Parcel(weight=3)

    assert parcel.model_dump() == {"id": None, "weight": 3}
    assert parcel == parcel


def test_the_settings_raise_on_first_use_before_init():
    with pytest.raises(CollectionNotInitializedError):
        Parcel(weight=1).beanie_model.settings


async def test_insert_raises_on_first_use_before_init():
    with pytest.raises(CollectionNotInitializedError) as caught:
        await Parcel(weight=1).insert()

    assert "init_beanie" in caught.value.beanie_hint


async def test_find_raises_on_first_use_before_init():
    with pytest.raises(CollectionNotInitializedError):
        await Parcel.find_all().to_list()


async def test_a_document_can_be_built_after_init():
    async with scratch_database("before_use") as database:
        result = await init_beanie(database=database, document_models=[Letter])
        try:
            assert Letter(sender="Ann").sender == "Ann"
        finally:
            await result.close()
