"""An attribute that is not a field: saved and read back with
`extra="allow"`, refused without it."""

import pytest
from pydantic import ConfigDict

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Flexible(Document):
    model_config = ConfigDict(extra="allow")

    quantity: int


class Strict(Document):
    quantity: int


@pytest.fixture
async def database():
    async with init(Flexible) as database:
        yield database


async def test_extra_attribute_is_saved_and_reloaded_when_extras_are_allowed(
    database,
):
    document = Flexible(quantity=5)
    document.extra_value = "bar"
    await document.save()

    reloaded = await Flexible.get(document.id)

    assert reloaded.extra_value == "bar"


def test_assigning_an_extra_attribute_raises_when_extras_are_not_allowed():
    document = Strict(quantity=5)

    with pytest.raises(ValueError):
        document.extra_value = "bar"
