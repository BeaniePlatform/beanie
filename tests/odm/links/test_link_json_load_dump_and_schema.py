"""A Link in JSON mode: text that is no id is a validation error."""

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Garage(Document):
    place: str = ""


class Owner(Document):
    name: str = ""


class Car(Document):
    plate: str = ""
    owner: Link[Owner] | None = None
    garage: Link[Garage] | None = None


@pytest.fixture
async def database():
    async with init(Garage, Owner, Car) as database:
        yield database


def test_text_that_is_no_id_is_an_error(database):
    with pytest.raises(ValidationError):
        Car.model_validate_json('{"owner": "not an id"}')
