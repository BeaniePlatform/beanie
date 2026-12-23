"""A class without soft delete is not affected by a link to a soft deleted
class: its link is fetched as before."""

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Mark(Document):
    text: str = ""

    class Settings:
        use_soft_delete = True


class Plain(Document):
    title: str = ""
    main: Link[Mark] | None = None


@pytest.fixture
async def database():
    async with init(Mark, Plain) as database:
        yield database


async def test_a_class_without_soft_delete_is_not_affected(database):
    mark = await Mark(text="one").insert()
    plain = await Plain(title="p", main=mark).insert()

    found = await Plain.find_one(Plain.id == plain.id, fetch_links=True)
    got = await Plain.get(plain.id, fetch_links=True)

    assert isinstance(found.main, Mark)
    assert isinstance(got.main, Mark)
