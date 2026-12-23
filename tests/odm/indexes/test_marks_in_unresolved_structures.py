"""A dataclass with a field type that is not known (a name that exists only for
the type checker): a mark of a field that is known is still refused, a field
that cannot be read is not guessed and not refused (docs/odm/indexes.md
"Index on one field"). `InstanceOf` keeps pydantic from building the schema
of the dataclass, so the document is defined and `init_beanie` can run."""

import dataclasses
from typing import TYPE_CHECKING, Annotated

import pytest
from pydantic import InstanceOf

from beanie import Document
from beanie.exceptions import ModelError
from beanie.fields import Indexed
from tests.support.database import init
from tests.support.indexes import index_names

pytestmark = pytest.mark.feature

if TYPE_CHECKING:
    Missing = int


@dataclasses.dataclass
class Ghosted:
    origin: "Missing | None" = None
    city: Annotated[str, Indexed()] = ""


class Notice(Document):
    ghosted: InstanceOf[Ghosted] | None = None


@dataclasses.dataclass
class Unreadable:
    origin: "Missing | None" = None
    city: str = ""


class Memo(Document):
    unreadable: InstanceOf[Unreadable] | None = None


async def test_a_type_that_cannot_be_read_is_not_refused():
    async with init(Memo) as thrown:
        names = await index_names(thrown.database["Memo"])

    assert names == []


async def test_a_known_mark_is_refused_beside_a_type_that_cannot_be_read():
    with pytest.raises(ModelError) as caught:
        async with init(Notice):
            pass

    assert str(caught.value) == (
        "Notice.ghosted: Indexed() on Ghosted.city has no effect inside an "
        "embedded model"
    )
    assert caught.value.beanie_hint == (
        "Declare the index in Settings.indexes with "
        "IndexModel([('ghosted.city', 1)])."
    )
