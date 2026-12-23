"""A DBRef, or a ready Link, that names another database than the one of the
target class is refused with a hint."""

import pytest
from bson import DBRef, ObjectId
from pydantic import ValidationError

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Alpha(Document):
    name: str = ""


class Holder(Document):
    alpha: Link[Alpha]


@pytest.fixture
async def database_name():
    async with init(Alpha, Holder) as database:
        yield database.name


def test_a_dbref_with_another_database_is_refused_with_a_hint(database_name):
    with pytest.raises(ValidationError, match="otherdb"):
        Holder(alpha=DBRef("Alpha", ObjectId(), "otherdb"))
    with pytest.raises(ValidationError, match="otherdb"):
        Holder(alpha=Link(DBRef("Alpha", ObjectId(), "otherdb"), Alpha))


def test_a_dbref_with_the_database_of_the_target_is_accepted(database_name):
    ident = ObjectId()
    holder = Holder(alpha=DBRef("Alpha", ident, database_name))
    assert holder.alpha.ref.id == ident
