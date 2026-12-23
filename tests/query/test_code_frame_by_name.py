"""`frame("name")` in the code that `read_code` reads is a Frame by collection
name: the steps, with no model behind it (docs/batteries/admin-data.md "Code
instead of a pipeline", docs/batteries/mcp.md "What the client gets"). With no
model there is nothing to check a name against, no soft delete setting to
add a filter for, and no link to open: the steps build their stages from what
the text says. A test with `usefixtures("database")` only needs the model bound
to a database; it does not read the database."""

import pytest

from beanie import Document
from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code
from tests.support.database import init

pytestmark = pytest.mark.feature


class Note(Document):
    title: str

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Note) as database:
        yield database


def test_a_sort_and_a_group_key_are_not_checked_against_any_model():
    query = read_code(
        'frame("orders").sort("anything").group_by("whatever")'
        ".agg(count=Count())"
    )
    assert query.pipeline == [
        {"$sort": {"anything": 1}},
        {
            "$group": {
                "_id": {"whatever": "$whatever"},
                "count": {"$sum": 1},
            }
        },
        {
            "$project": {
                "_id": 0,
                "whatever": "$_id.whatever",
                "count": "$count",
            }
        },
    ]


def test_a_function_of_a_column_is_not_checked_against_any_model():
    query = read_code('frame("orders").with_columns(shout=Upper("whatever"))')
    assert query.pipeline == [{"$set": {"shout": {"$toUpper": "$whatever"}}}]


def test_an_accumulator_and_a_window_sort_are_not_checked_against_any_model():
    summed = read_code(
        'frame("orders").group_by("shout").agg(total=Sum("no_such"))'
    )
    assert summed.pipeline[0]["$group"]["total"] == {"$sum": "$no_such"}
    ranked = read_code(
        'frame("orders").with_columns(place=Rank().over(sort="no_such"))'
    )
    assert ranked.pipeline == [
        {
            "$setWindowFields": {
                "sortBy": {"no_such": 1},
                "output": {"place": {"$rank": {}}},
            }
        }
    ]


@pytest.mark.usefixtures("database")
def test_a_frame_of_a_model_checks_the_names_that_a_frame_by_name_does_not():
    code = 'Note.find().frame().sort("anything")'
    with pytest.raises(CodeError, match="anything"):
        read_code(code, models={"Note": Note})
    assert read_code('frame("notes").sort("anything")').pipeline == [
        {"$sort": {"anything": 1}}
    ]


def test_a_frame_by_name_adds_no_soft_delete_filter():
    assert read_code('frame("orders")').pipeline == []


def test_a_frame_by_name_knows_no_link_and_adds_no_lookup():
    query = read_code('frame("orders").select("total", "customer")')
    assert query.pipeline == [{"$project": {"total": 1, "customer": 1}}]


@pytest.mark.usefixtures("database")
async def test_a_frame_by_name_shows_the_soft_deleted_rows():
    await Note(title="kept").insert()
    await (await Note(title="gone").insert()).delete()
    by_model = await Note.find().frame().to_list()
    assert sorted(row["title"] for row in by_model) == ["kept"]
    collection = Note.get_pymongo_collection()
    query = read_code(f'frame("{collection.name}").sort("title")')
    cursor = await collection.aggregate(query.pipeline)
    rows = await cursor.to_list()
    assert sorted(row["title"] for row in rows) == ["gone", "kept"]
