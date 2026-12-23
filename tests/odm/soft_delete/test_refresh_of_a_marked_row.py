"""`refresh()` of a document whose row is marked as deleted names the mark and
the way out, like the seven other writes (row D26): the same text and the same
hint for all eight methods, and `with_deleted=True` loads the row."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.contract


class Note(Document):
    text: str = ""
    n: int = 0
    seen: bool = False

    class Settings:
        use_soft_delete = True
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Note) as database:
        yield database


async def _save(note):
    return await note.save()


async def _save_changes(note):
    note.text = "x"
    return await note.save_changes()


async def _update(note):
    return await note.update(Set({"text": "z"}))


async def _set(note):
    return await note.set({"text": "z"})


async def _inc(note):
    return await note.inc({"n": 1})


async def _current_date(note):
    return await note.current_date({"seen": True})


async def _replace(note):
    return await note.replace()


async def _refresh(note):
    return await note.refresh()


WRITES = [
    _save,
    _save_changes,
    _update,
    _set,
    _inc,
    _current_date,
    _replace,
    _refresh,
]


@pytest.mark.parametrize("write", WRITES, ids=lambda write: write.__name__)
async def test_a_write_to_a_marked_row_names_the_mark_and_the_way_out(
    database, write
):
    note = await Note(text="a").insert()
    await note.delete()
    with pytest.raises(DocumentNotFoundError) as error:
        await write(note)
    assert str(error.value) == (
        f"the Note {note.id} is not found: a row that is marked as deleted "
        "is found only with with_deleted=True"
    )
    assert error.value.beanie_hint == (
        "Call restore() on the Note to bring it back, or pass "
        "with_deleted=True to write the marked row."
    )
    rows = await Note.find(with_deleted=True).to_list()
    assert [(row.id, row.text, row.is_deleted()) for row in rows] == [
        (note.id, "a", True)
    ]


async def test_refresh_with_deleted_loads_the_marked_row(database):
    note = await Note(text="a").insert()
    await note.delete()
    await Note.find_one(Note.id == note.id, with_deleted=True).update(
        Set({"text": "changed"})
    )
    await note.refresh(with_deleted=True)
    assert note.text == "changed"
    assert note.is_deleted() is True
