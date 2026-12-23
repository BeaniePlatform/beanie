"""After `save_changes()` the object holds what a reload would give, except
for a `Field(exclude=True)` field: it is not stored, and every write (insert,
save, save_changes, replace) keeps the value the object holds, also inside a
nested model, while the reload has the default. A `None` that is not written
(`keep_nulls = False`) comes back as its default after `save_changes()`;
`save()` does not reload, so the object keeps the `None`."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class SecretPart(BaseModel):
    shown: int = 0
    hidden: str = Field(default="default", exclude=True)


class SecretNote(Document):
    size: int = 0
    secret: str = Field(default="default", exclude=True)
    inner: SecretPart = SecretPart()

    class Settings:
        use_state_management = True


class ValidatedSecretNote(Document):
    size: int = 0
    secret: str = Field(default="default", exclude=True)
    inner: SecretPart = SecretPart()

    class Settings:
        validate_on_save = True
        use_state_management = True


class NoteWithoutNulls(Document):
    size: int = 0
    memo: str | None = "default"

    class Settings:
        keep_nulls = False
        use_state_management = True


class SealedNote(Document):
    size: int = 0
    memo: str | None = "default"
    token: str = Field(default="default", exclude=True)
    part: SecretPart = SecretPart()

    class Settings:
        keep_nulls = False
        use_state_management = True


@pytest.fixture
async def database():
    async with init(
        SecretNote, ValidatedSecretNote, NoteWithoutNulls, SealedNote
    ) as database:
        yield database


def filled(model):
    return model(
        size=1, secret="mine", inner=SecretPart(shown=1, hidden="mine")
    )


async def insert(document):
    return await document.insert()


async def save(document):
    document.size = 2
    return await document.save()


async def save_changes(document):
    document.size = 2
    return await document.save_changes()


async def replace(document):
    document.size = 2
    return await document.replace()


@pytest.mark.parametrize("model", [SecretNote, ValidatedSecretNote])
@pytest.mark.parametrize("write", [save, save_changes, replace])
async def test_a_write_of_a_stored_document_keeps_the_excluded_values(
    database, model, write
):
    document = await filled(model).insert()
    await write(document)
    reloaded = await model.get(document.id)
    assert document.secret == "mine"
    assert document.inner.hidden == "mine"
    assert reloaded.secret == "default"
    assert reloaded.inner.hidden == "default"
    assert document.inner.shown == reloaded.inner.shown == 1
    assert document.size == reloaded.size == 2


@pytest.mark.parametrize("model", [SecretNote, ValidatedSecretNote])
async def test_an_insert_keeps_the_excluded_values(database, model):
    document = await insert(filled(model))
    reloaded = await model.get(document.id)
    assert document.secret == "mine"
    assert document.inner.hidden == "mine"
    assert reloaded.secret == "default"
    assert reloaded.inner.hidden == "default"


async def test_a_save_that_inserts_keeps_the_excluded_values(database):
    document = await filled(SecretNote).save()
    assert document.secret == "mine"
    assert document.inner.hidden == "mine"


@pytest.mark.parametrize(
    "write, memo", [(save, None), (save_changes, "default")]
)
async def test_an_excluded_value_stays_when_a_none_that_is_not_written_is_written(
    database, write, memo
):
    document = await SealedNote(
        size=1, memo="mine", token="mine", part=SecretPart(hidden="mine")
    ).insert()
    document.memo = None
    await write(document)
    assert document.memo == memo
    assert document.token == "mine"
    assert document.part.hidden == "mine"


async def test_save_keeps_a_none_that_was_not_written(database):
    document = await NoteWithoutNulls(size=1, memo="mine").insert()
    document.memo = None
    await document.save()
    reloaded = await NoteWithoutNulls.get(document.id)
    assert document.memo is None
    assert reloaded.memo == "default"


async def test_an_excluded_field_is_not_stored(database):
    document = await filled(SecretNote).insert()
    raw = await SecretNote.get_pymongo_collection().find_one(
        {"_id": document.id}
    )
    assert "secret" not in raw
    assert "hidden" not in raw["inner"]


async def test_save_changes_too_for_a_none_that_is_not_written(database):
    document = await NoteWithoutNulls(size=1, memo="mine").insert()
    document.memo = None
    await document.save_changes()
    reloaded = await NoteWithoutNulls.get(document.id)
    assert document.memo == reloaded.memo == "default"
