"""Two members of a class family that declare an index on the same key with
other options are refused at `init_beanie`, before the collection is made
(docs/odm/indexes.md "Indexes of a class family")."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.exceptions import InitError
from beanie.fields import Indexed
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.contract


class Vehicle(Document):
    color: Annotated[str, Indexed()] = ""

    class Settings:
        is_root = True


class Car(Vehicle):
    color: Annotated[str, Indexed(unique=True)] = ""


async def test_the_same_key_with_other_options_is_refused_naming_both_classes():
    async with scratch_database("family") as database:
        with pytest.raises(InitError) as caught:
            await init_on(database, Vehicle, Car)

        collections = await database.list_collection_names()

    error = caught.value
    assert str(error) == (
        "Vehicle and Car declare an index on color in the collection "
        "'Vehicle' with different options."
    )
    assert error.beanie_hint == (
        "Declare the index with the same options in both classes, or in one "
        "class only."
    )
    assert error.beanie_code == "init"
    assert "Vehicle" not in collections
