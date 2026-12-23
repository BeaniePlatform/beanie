"""A write that finds no live row explains itself from the stored row: the
mark is read under the key of the class, not under the default key (rows D3,
D26). A class with `deleted_key = "gone"`, one with the default key and a
database initialised with `v2_compatibility=True` all say that the row is
marked as deleted."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from tests.support.database import init

pytestmark = pytest.mark.feature


class NamedKeyNote(Document):
    name: str

    class Settings:
        use_soft_delete = True
        deleted_key = "gone"


class SoftNote(Document):
    name: str

    class Settings:
        use_soft_delete = True


async def refuse_a_stale_replace(model):
    first = await model(name="a").insert()
    stale = await model.get(first.id)
    await first.delete()
    stale.name = "b"
    with pytest.raises(DocumentNotFoundError) as caught:
        await stale.replace()
    assert "marked as deleted" in str(caught.value)


@pytest.mark.parametrize("model", [NamedKeyNote, SoftNote])
async def test_a_write_to_a_marked_row_says_it_is_marked(model):
    async with init(model):
        await refuse_a_stale_replace(model)


async def test_v2_compatibility_reads_the_2x_mark():
    async with init(SoftNote, v2_compatibility=True):
        await refuse_a_stale_replace(SoftNote)
