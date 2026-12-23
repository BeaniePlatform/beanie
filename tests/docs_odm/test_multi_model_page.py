"""docs/odm/multi-model.md: the examples of the page run and give the results
the page shows (BEANI-2360 F36, F37). The "Keep the root empty" section has
its own file, `test_multi_model_root_page.py`."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import BeanieError
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "multi-model.md"


class Shapes(Document):
    class Settings:
        name = "docs_multi_model_shapes"
        is_root = True


class Circle(Shapes):
    radius: float
    color: str = "red"


class Square(Shapes):
    side: float
    color: str = "red"


class Colour(BaseModel):
    color: str


@pytest.fixture
async def shapes(fresh):
    db = await fresh(Shapes, Circle, Square)
    await Circle(radius=1.5).insert()
    await Square(side=2, color="blue").insert()
    await Circle(radius=3, color="blue").insert()
    return db["docs_multi_model_shapes"]


async def test_the_members_are_stored_in_the_collection_of_the_root(shapes):
    stored = [
        {k: v for k, v in row.items() if k != "_id"}
        async for row in shapes.find().sort("_id")
    ]
    assert stored == [
        {"_class_id": "Shapes.Circle", "radius": 1.5, "color": "red"},
        {"_class_id": "Shapes.Square", "side": 2.0, "color": "blue"},
        {"_class_id": "Shapes.Circle", "radius": 3.0, "color": "blue"},
    ]


async def test_a_query_on_a_member_returns_only_that_class(shapes):
    found = await Circle.find().to_list()

    assert [type(s) for s in found] == [Circle, Circle]
    assert await Circle.count() == 2


async def test_a_query_on_the_root_covers_the_collection(shapes):
    everything = await Shapes.find({}, with_children=True).to_list()
    assert [type(s) for s in everything] == [Circle, Square, Circle]

    blue = await Shapes.find({"color": "blue"}, with_children=True).to_list()
    assert [type(s) for s in blue] == [Square, Circle]

    square = await Shapes.find_one({"side": 2}, with_children=True)
    assert type(square) is Square

    assert await Shapes.find(with_children=True).count() == 3


async def test_the_other_find_options_work_on_the_root(fresh):
    await fresh(Shapes, Circle, Square)
    for shape in (
        Circle(radius=1, color="green"),
        Square(side=2, color="red"),
        Circle(radius=3, color="blue"),
        Square(side=4, color="amber"),
    ):
        await shape.insert()

    found = await Shapes.find_all(
        skip=1, limit=1, sort="color", with_children=True
    ).to_list()

    # sorted by colour: amber, blue, green, red; skip 1 and limit 1 give blue
    assert [(type(s), s.color) for s in found] == [(Circle, "blue")]


async def test_a_projection_on_the_root(shapes):
    colours = await Shapes.find(
        {"color": "blue"}, projection_model=Colour, with_children=True
    ).to_list()

    assert colours == [Colour(color="blue"), Colour(color="blue")]


async def test_an_aggregation_on_the_root(shapes):
    result = await Shapes.aggregate(
        [{"$group": {"_id": "$color", "n": {"$sum": 1}}}],
        with_children=True,
    ).to_list()

    assert sorted(result, key=lambda r: r["_id"]) == [
        {"_id": "blue", "n": 2},
        {"_id": "red", "n": 1},
    ]


async def test_a_delete_on_the_root_removes_the_rows_of_every_member(shapes):
    await Shapes.find({"color": "blue"}, with_children=True).delete()

    left = await Shapes.find({}, with_children=True).to_list()
    assert [type(s) for s in left] == [Circle]


async def test_a_member_with_the_old_alias_reads_the_old_rows(fresh):
    class OldShapes(Document):
        class Settings:
            name = "docs_multi_model_old"
            is_root = True

    class OldCircle(OldShapes):
        radius: float

        class Settings:
            class_value = "circle"

    db = await fresh(OldShapes, OldCircle)
    await db["docs_multi_model_old"].insert_one(
        {"_class_id": "circle", "radius": 2.0}
    )

    found = await OldShapes.find({}, with_children=True).to_list()

    assert [type(s) for s in found] == [OldCircle]


async def test_the_removed_union_doc_setting_is_refused_with_a_hint(fresh):
    class UnionRoot(Document):
        class Settings:
            name = "docs_multi_model_union"
            is_root = True

    class UnionMember(Document):
        class Settings:
            name = "circle"
            union_doc = UnionRoot

    with pytest.raises(BeanieError) as caught:
        await fresh(UnionRoot, UnionMember)
    assert "union_doc" in str(caught.value)
    assert caught.value.beanie_hint


async def test_a_root_that_is_not_in_the_list_is_set_up_with_its_members(
    fresh,
):
    db = await fresh(Circle, Square)

    assert Circle.beanie_family.parent is Shapes
    assert Circle.beanie_model.collection_name == "docs_multi_model_shapes"
    assert sorted(Shapes.beanie_family.children) == [
        "Shapes.Circle",
        "Shapes.Square",
    ]
    await Circle(radius=1).insert()
    await Square(side=2).insert()
    found = await Shapes.find({}, with_children=True).to_list()
    assert [type(s) for s in found] == [Circle, Square]
    assert await db["docs_multi_model_shapes"].count_documents({}) == 2


def test_the_page_does_not_demand_the_root_in_the_list():
    page = PAGE.read_text(encoding="utf8")
    assert "Always put the root" not in page
