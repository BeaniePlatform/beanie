"""docs/odm/multi-model.md, "Keep the root empty": the example of the page
does what the page says (BEANI-2136)."""

import pytest

from beanie import Document
from tests.support.process import REPOSITORY


class EmptyRootShape(Document):
    class Settings:
        name = "docs_multi_model_empty_root"
        is_root = True


class EmptyRootCircle(EmptyRootShape):
    radius: float


class EmptyRootSquare(EmptyRootShape):
    side: float


@pytest.fixture
async def shapes(fresh):
    db = await fresh(EmptyRootShape, EmptyRootCircle, EmptyRootSquare)
    return db["docs_multi_model_empty_root"]


async def test_an_instance_of_the_root_is_stored_and_read_as_the_root(shapes):
    await EmptyRootCircle(radius=1).insert()
    await EmptyRootSquare(side=2).insert()
    await EmptyRootShape().insert()

    stored = sorted([row["_class_id"] async for row in shapes.find()])
    assert stored == [
        "EmptyRootShape",
        "EmptyRootShape.EmptyRootCircle",
        "EmptyRootShape.EmptyRootSquare",
    ]
    everything = await EmptyRootShape.find(with_children=True).to_list()
    assert sorted(type(s).__name__ for s in everything) == [
        "EmptyRootCircle",
        "EmptyRootShape",
        "EmptyRootSquare",
    ]


async def test_the_rows_of_the_root_are_found_and_deleted_by_the_root(shapes):
    await EmptyRootCircle(radius=1).insert()
    await EmptyRootShape().insert()
    await EmptyRootShape().insert()

    # the page: a query on the root without `with_children` finds only the
    # rows that are instances of the root itself
    strays = await EmptyRootShape.find().to_list()
    assert [type(s) for s in strays] == [EmptyRootShape, EmptyRootShape]

    await EmptyRootShape.find().delete()

    assert await EmptyRootShape.find().to_list() == []
    left = await EmptyRootShape.find(with_children=True).to_list()
    assert [type(s) for s in left] == [EmptyRootCircle]


def test_the_page_has_the_section_and_the_migration_note_links_to_it():
    docs = REPOSITORY / "docs"
    page = (docs / "odm" / "multi-model.md").read_text(encoding="utf8")
    assert "## Keep the root empty" in page
    assert '_class_id": "Shapes"' in page
    note = (docs / "project" / "migrating-from-2x.md").read_text("utf8")
    assert "multi-model.md#keep-the-root-empty" in note
