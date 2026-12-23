"""A write of a document whose row is marked as deleted says why, with a text
that names the model and the id and a hint that names `restore()` (row D26,
D27). A class with a revision tells the marked row from a revision clash."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotFoundError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature

RULE = "a row that is marked as deleted is found only with with_deleted=True"


class SoftNote(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True
        use_state_management = True


class SoftRevisedNote(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True
        use_revision = True
        use_state_management = True


class SoftTask(Document):
    n: int = 0

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(SoftNote, SoftRevisedNote, SoftTask) as database:
        yield database


async def _save_changes(document):
    document.n = 5
    return await document.save_changes()


OPERATIONS = {
    "save": lambda d: d.save(),
    "update": lambda d: d.update(Set({"n": 2})),
    "replace": lambda d: d.replace(),
    "save_changes": _save_changes,
}


async def _marked(model):
    document = await model(n=1).insert()
    await document.delete()
    return document


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("model", [SoftNote, SoftRevisedNote])
async def test_a_marked_row_is_a_not_found_with_the_restore_hint(
    database, model, operation
):
    document = await _marked(model)
    with pytest.raises(DocumentNotFoundError) as error:
        await OPERATIONS[operation](document)
    assert str(error.value) == (
        f"the {model.__name__} {document.id} is not found: {RULE}"
    )
    assert error.value.beanie_hint == (
        f"Call restore() on the {model.__name__} to bring it back, or pass "
        "with_deleted=True to write the marked row."
    )


async def test_a_new_object_with_the_id_of_a_marked_row_is_refused_and_bound(
    database,
):
    stored = await SoftTask(n=1).insert()
    await stored.delete()
    again = SoftTask(n=2)
    again.id = stored.id
    assert again.remembered_database() is None
    with pytest.raises(DocumentNotFoundError) as error:
        await again.save()
    assert str(error.value) == (
        f"the SoftTask {stored.id} is not found: {RULE}"
    )
    assert error.value.beanie_hint == (
        "Call restore() on the SoftTask to bring it back, or pass "
        "with_deleted=True to write the marked row."
    )
    # the refusal came from Beanie, not from the server: the object stays
    # bound to the database it was sent to
    bound = again.remembered_database()
    assert bound is not None
    assert bound.name == database.name
