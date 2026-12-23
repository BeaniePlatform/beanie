"""A field declared with `Field(frozen=True)` does not break writing: a new
document, a loaded one and `replace()` keep the value (issue 863)."""

import pytest
from pydantic import Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Locked(Document):
    name: str
    code: str = Field(frozen=True)


@pytest.fixture
async def database():
    async with init(Locked) as database:
        yield database


async def test_save_of_a_new_document_with_a_frozen_field(database):
    document = Locked(name="test", code="constant")
    await document.save()

    fetched = await Locked.get(document.id)

    assert fetched is not None
    assert fetched.name == "test"
    assert fetched.code == "constant"


async def test_save_of_a_loaded_document_with_a_frozen_field(database):
    document = await Locked(name="original", code="locked").insert()

    fetched = await Locked.get(document.id)
    assert fetched is not None
    fetched.name = "updated"
    await fetched.save()

    refetched = await Locked.get(document.id)
    assert refetched.name == "updated"
    assert refetched.code == "locked"


async def test_replace_of_a_document_with_a_frozen_field(database):
    document = await Locked(name="before", code="permanent").insert()

    fetched = await Locked.get(document.id)
    fetched.name = "after"
    await fetched.replace()

    refetched = await Locked.get(document.id)
    assert refetched.name == "after"
    assert refetched.code == "permanent"
