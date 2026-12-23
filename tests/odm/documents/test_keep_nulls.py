"""`keep_nulls` of `Settings`: with the default a field that is None is
written as null; with `keep_nulls = False` it is not written, on insert,
insert_many, save and save of a changed document."""

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class StepPart(BaseModel):
    note: str | None = None
    count: int = 0


class Profile(Document):
    nick: str | None = None
    step: StepPart = StepPart()
    items: list[int | None] = []

    class Settings:
        keep_nulls = False


class ProfileKept(Document):
    nick: str | None = None
    step: StepPart = StepPart()


class SketchPart(BaseModel):
    note: str | None = None
    count: int


class Sketch(Document):
    nick: str | None = None
    part: SketchPart

    class Settings:
        keep_nulls = False


class Draft(Document):
    title: str
    summary: str | None = None

    class Settings:
        use_revision = True
        keep_nulls = False


@pytest.fixture
async def database():
    async with init(Profile, ProfileKept, Sketch, Draft) as database:
        yield database


async def raw(model, document):
    return await model.get_pymongo_collection().find_one({"_id": document.id})


async def test_a_none_field_is_written_as_null_by_default(database):
    document = await ProfileKept().save()

    stored = await raw(ProfileKept, document)

    assert stored["nick"] is None
    assert stored["step"]["note"] is None


async def test_keep_nulls_off_removes_none_fields_also_nested(database):
    document = await Profile(items=[1, None, 3]).save()

    stored = await raw(Profile, document)

    assert "nick" not in stored
    assert "note" not in stored["step"]
    assert stored["step"]["count"] == 0
    assert stored["items"] == [1, None, 3]


async def test_keep_nulls_off_removes_a_field_that_became_none(database):
    document = await Profile(nick="x").insert()
    document.nick = None
    document.step.note = None

    await document.save()

    stored = await raw(Profile, document)
    assert "nick" not in stored


async def test_insert_leaves_out_the_none_fields(database):
    document = Sketch(part=SketchPart(count=10))

    await document.insert()

    loaded = await Sketch.get(document.id)
    assert loaded.part.count == 10
    assert loaded.part.note is None
    assert loaded.nick is None
    assert await raw(Sketch, document) == {
        "_id": document.id,
        "part": {"count": 10},
    }


async def test_insert_many_leaves_out_the_none_fields(database):
    documents = [Sketch(part=SketchPart(count=count)) for count in (10, 11)]

    await Sketch.insert_many(documents)

    for document, count in zip(documents, (10, 11), strict=True):
        assert await raw(Sketch, document) == {
            "_id": document.id,
            "part": {"count": count},
        }
    loaded = await Sketch.find_all().to_list()
    assert len(loaded) == 2
    assert all(item.nick is None and item.part.note is None for item in loaded)


async def test_save_of_a_new_document_with_a_revision_and_no_nulls(database):
    """Regression test for issue 958: no OperationFailure from conflicting
    $set and $unset on the revision id."""
    document = Draft(title="test")

    await document.save()

    loaded = await Draft.get(document.id)
    assert loaded.title == "test"
    assert loaded.summary is None
    stored = await raw(Draft, document)
    assert "summary" not in stored
    assert "_revision_id" in stored


async def test_save_of_a_stored_document_with_a_revision_and_no_nulls(
    database,
):
    document = await Draft(title="original").insert()

    document.title = "updated"
    document.summary = "added"
    await document.save()

    loaded = await Draft.get(document.id)
    assert loaded.title == "updated"
    assert loaded.summary == "added"

    document.summary = None
    await document.save()

    loaded = await Draft.get(document.id)
    assert loaded.summary is None
    stored = await raw(Draft, document)
    assert "summary" not in stored
    assert "_revision_id" in stored


async def test_save_with_no_none_field_sends_no_empty_unset(database):
    """With nothing to unset the save must not send an empty $unset, which
    the server refuses with an OperationFailure."""
    document = await Draft(title="test", summary="present").insert()

    document.title = "changed"
    await document.save()

    loaded = await Draft.get(document.id)
    assert loaded.title == "changed"
    assert loaded.summary == "present"
