"""A Frame of a model with soft delete hides the soft deleted rows, like
`Model.find()` and `Model.aggregate()` do (docs/frame/index.md "Soft delete").
`find(with_deleted=True).frame()` sees them. A model without soft delete gets
no extra stage."""

import json

import pytest

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Note(Document):
    number: int
    kind: str

    class Settings:
        use_soft_delete = True


class Memo(Document):
    number: int
    kind: str = ""


@pytest.fixture
async def database():
    async with init(Note, Memo) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


async def make_rows():
    """Four rows, number 1 to 4; the rows 1 and 2 are soft deleted."""
    rows = [
        await Note(number=i, kind="a" if i % 2 else "b").insert()
        for i in range(1, 5)
    ]
    await rows[0].delete()
    await rows[1].delete()


def test_the_pipeline_starts_with_the_filter_of_the_model(database):
    pipeline = stages(Frame(Note))
    assert pipeline[0] == {"$match": {"_deleted_at": None}}


def test_a_model_without_soft_delete_gets_no_extra_stage(database):
    assert stages(Frame(Memo).filter({"number": 1})) == [
        {"$match": {"number": 1}}
    ]
    assert stages(Frame(Memo)) == []


def test_steps_come_after_the_filter(database):
    pipeline = stages(Frame(Note).filter({"number": {"$gt": 1}}))
    assert pipeline[0] == {"$match": {"_deleted_at": None}}
    assert {"$match": {"number": {"$gt": 1}}} in pipeline[1:]


def test_a_find_query_that_sees_deleted_rows_adds_no_filter(database):
    pipeline = stages(Note.find(with_deleted=True).frame())
    assert pipeline == []


def test_a_find_query_that_hides_deleted_rows_has_the_filter_once(database):
    pipeline = stages(Note.find().frame())
    assert pipeline.count({"$match": {"_deleted_at": None}}) == 1


async def test_the_frame_of_a_model_hides_soft_deleted_rows(database):
    await make_rows()
    rows = await Frame(Note).to_list()
    assert sorted(r["number"] for r in rows) == [3, 4]


async def test_the_frame_agrees_with_find_and_aggregate(database):
    await make_rows()
    model = Note
    from_find = await model.find().count()
    from_frame = await Frame(model).count().value()
    from_find_frame = await model.find().frame().count().value()
    from_aggregate = (await model.aggregate([{"$count": "n"}]).to_list())[0][
        "n"
    ]
    assert from_find == from_frame == from_find_frame == from_aggregate == 2


async def test_a_find_query_with_deleted_rows_shows_them_all(database):
    await make_rows()
    rows = await Note.find(with_deleted=True).frame().to_list()
    assert sorted(r["number"] for r in rows) == [1, 2, 3, 4]


async def test_a_group_does_not_count_deleted_rows(database):
    await make_rows()
    rows = await Frame(Note).group_by("kind").agg(n=agg.Count()).to_list()
    assert {r["kind"]: r["n"] for r in rows} == {"a": 1, "b": 1}


async def test_a_window_does_not_see_deleted_rows(database):
    await make_rows()
    rows = await (
        Frame(Note)
        .with_columns(total=agg.Sum("number").over(window="all"))
        .select("number", "total")
        .to_list()
    )
    assert sorted((r["number"], r["total"]) for r in rows) == [
        (3, 7),
        (4, 7),
    ]


async def test_a_frame_joined_in_by_concat_hides_deleted_rows_too(database):
    await make_rows()
    model = Note
    rows = await (
        Frame(model)
        .filter({"number": 3})
        .select("number")
        .concat(Frame(model).select("number"))
        .to_list()
    )
    assert sorted(r["number"] for r in rows) == [3, 3, 4]


async def test_a_restored_row_is_seen_again(database):
    await make_rows()
    model = Note
    await model.find(model.number == 1, with_deleted=True).restore()
    rows = await Frame(model).to_list()
    assert sorted(r["number"] for r in rows) == [1, 3, 4]


async def test_a_frame_of_a_model_without_soft_delete_is_not_changed(database):
    for i in range(3):
        await Memo(number=i).insert()
    assert await Frame(Memo).count().value() == 3
