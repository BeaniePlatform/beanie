"""`pivot` with values of `on` that clash (docs/frame/group.md "pivot"): like
Polars, a value that gives the name of the index column is a loud error and
never overwrites the index; a missing value and the text "(none)", null and a
missing value, 1 and "1" are never merged silently. The clash is found from
the values before the rows are read, on every way to read them, and the
error is the same `QueryError` with its hint."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float = 0.0


class Reading(Document):
    text: str
    tag: str | int | None = None


class Archived(Document):
    text: str
    tag: str | None = None

    class Settings:
        use_soft_delete = True


class Survey(Document):
    label: str
    kind: str | None = None


class Narrow(BaseModel):
    text: str


@pytest.fixture
async def database():
    async with init(Product, Reading, Archived, Survey) as database:
        yield database


async def insert_clashing_readings():
    await Reading(text="a", tag="x").insert()
    await Reading(text="b", tag="(none)").insert()
    await Reading(text="b").insert()


def pivoted():
    return Reading.find().frame().pivot(index="text", on="tag")


HINT = "Rename the index column or filter the clashing value out of `on`."


async def test_a_value_equal_to_the_index_name_raises_and_names_the_way_out(
    database,
):
    await Product(name="Ham", category="meat", price=1.0).insert()
    await Product(name="category", category="dairy", price=2.0).insert()
    with pytest.raises(QueryError) as caught:
        await (
            Product.find().frame().pivot(index="category", on="name").to_list()
        )
    assert "the index column 'category'" in str(caught.value)
    assert caught.value.beanie_hint == HINT


async def test_the_text_none_beside_a_missing_value_is_not_merged_silently(
    database,
):
    await insert_clashing_readings()
    with pytest.raises(QueryError) as caught:
        await pivoted().to_list()
    assert "the text '(none)'" in str(caught.value)
    assert caught.value.beanie_hint == HINT


async def test_two_values_with_one_text_are_refused(database):
    await Reading(text="a", tag=1).insert()
    await Reading(text="a", tag="1").insert()
    with pytest.raises(QueryError):
        await pivoted().to_list()


async def test_null_and_a_missing_value_are_two_values_and_clash(database):
    await Reading(text="a", tag=None).insert()
    await Reading.get_pymongo_collection().insert_one({"text": "a"})
    with pytest.raises(QueryError):
        await pivoted().to_list()


async def test_a_step_after_the_pivot_does_not_hide_the_clash(database):
    await insert_clashing_readings()
    with pytest.raises(QueryError):
        await pivoted().select("text").to_list()
    with pytest.raises(QueryError):
        await pivoted().sort("text").limit(5).to_list()
    with pytest.raises(QueryError):
        await pivoted().value()


async def test_a_projection_model_does_not_hide_the_clash(database):
    await insert_clashing_readings()
    frame = Reading.find().frame(projection_model=Narrow)
    with pytest.raises(QueryError):
        await frame.pivot(index="text", on="tag").to_list()


async def test_a_pivot_inside_a_facet_branch_is_refused_too(database):
    await insert_clashing_readings()
    frame = (
        Reading.find()
        .frame()
        .facet(table=lambda branch: branch.pivot(index="text", on="tag"))
    )
    with pytest.raises(QueryError):
        await frame.to_list()


async def test_a_pivot_in_a_frame_that_is_concatenated_is_refused_too(
    database,
):
    await insert_clashing_readings()
    other = pivoted()
    frame = Reading.find().frame().select("text").concat(other)
    with pytest.raises(QueryError):
        await frame.to_list()


async def test_only_the_rows_of_the_frame_count_for_the_clash(database):
    await insert_clashing_readings()
    rows = await (
        Reading.find(Reading.text == "a")
        .frame()
        .pivot(index="text", on="tag")
        .to_list()
    )
    assert rows == [{"text": "a", "x": 1}]


async def test_a_pivot_without_a_clash_is_unchanged(database):
    await Reading(text="a", tag="x").insert()
    await Reading(text="b", tag="y").insert()
    await Reading(text="b").insert()
    assert await pivoted().to_list() == [
        {"text": "a", "x": 1},
        {"text": "b", "y": 1, "(none)": 1},
    ]
    assert await pivoted().to_aggregation_query().to_list() == [
        {"text": "a", "x": 1},
        {"text": "b", "y": 1, "(none)": 1},
    ]


async def test_a_value_that_looks_like_a_marker_is_only_a_value(database):
    await Reading(text="a", tag="beanie-pivot-clash:text:").insert()
    await Reading(text="b", tag="_pivot_clash").insert()
    assert await pivoted().to_list() == [
        {"text": "a", "beanie-pivot-clash:text:": 1},
        {"text": "b", "_pivot_clash": 1},
    ]


async def test_a_row_that_soft_delete_hides_does_not_make_a_clash(database):
    await Archived(text="a", tag="x").insert()
    gone = await Archived(text="a", tag="x").insert()
    await gone.delete()
    await Archived(text="a", tag="y").insert()
    rows = (
        await Archived.find().frame().pivot(index="text", on="tag").to_list()
    )
    assert rows == [{"text": "a", "x": 1, "y": 1}]
    clashing = await Archived(text="b").insert()
    await clashing.delete()
    await Archived(text="b", tag="(none)").insert()
    rows = (
        await Archived.find().frame().pivot(index="text", on="tag").to_list()
    )
    assert rows == [{"text": "a", "x": 1, "y": 1}, {"text": "b", "(none)": 1}]


async def test_a_filter_before_a_facet_keeps_the_clash_out_of_its_branch(
    database,
):
    await insert_clashing_readings()
    frame = (
        Reading.find()
        .frame()
        .filter(Reading.text == "a")
        .facet(table=lambda branch: branch.pivot(index="text", on="tag"))
    )
    assert await frame.to_list() == [{"table": [{"text": "a", "x": 1}]}]


async def test_a_frame_made_from_the_model_leaves_the_hidden_rows_out_of_the_clash(
    database,
):
    await Archived(text="a", tag="x").insert()
    clashing = await Archived(text="a").insert()
    await clashing.delete()
    await Archived(text="a", tag="(none)").insert()
    rows = await Frame(Archived).pivot(index="text", on="tag").to_list()
    assert rows == [{"text": "a", "x": 1, "(none)": 1}]


async def test_the_raw_aggregation_query_raises_the_same_error_with_its_hint(
    database,
):
    await insert_clashing_readings()
    with pytest.raises(QueryError) as caught:
        await pivoted().to_aggregation_query().to_list()
    assert "the text '(none)'" in str(caught.value)
    assert caught.value.beanie_hint == HINT


async def test_both_ways_to_read_give_one_message(database):
    await insert_clashing_readings()
    with pytest.raises(QueryError) as frame_error:
        await pivoted().to_list()
    with pytest.raises(QueryError) as query_error:
        await pivoted().to_aggregation_query().to_list()
    assert str(frame_error.value) == str(query_error.value)


async def test_a_step_of_the_aggregation_query_keeps_the_clash_check(database):
    await insert_clashing_readings()
    query = pivoted().to_aggregation_query().limit(5).skip(0)
    with pytest.raises(QueryError):
        await query.to_list()


async def test_a_pivot_of_another_collection_that_is_concatenated_is_asked_there(
    database,
):
    await Reading(text="a", tag="x").insert()
    await Survey(label="b", kind="(none)").insert()
    await Survey(label="b").insert()
    other = Survey.find().frame().pivot(index="label", on="kind")
    frame = Reading.find().frame().select("text").concat(other)
    with pytest.raises(QueryError):
        await frame.to_list()
