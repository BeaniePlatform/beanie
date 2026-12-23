"""A read with children applies the soft-delete rule of every class it reads,
not the rule of the class it was called on (row D31). A root without soft
delete and a child with it: the root read must not show the rows that the
child deleted."""

import pytest

from beanie import Document
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Shape(Document):
    """The root: no soft delete, no fields."""

    class Settings:
        is_root = True


class Circle(Shape):
    radius: float = 0

    class Settings:
        use_soft_delete = True


class Square(Shape):
    side: float = 0


class Cover(Document):
    """The reverse: the root has soft delete, a child has none."""

    class Settings:
        is_root = True
        use_soft_delete = True


class Lid(Cover):
    n: int = 0


class Box(Cover):
    m: int = 0

    class Settings:
        use_soft_delete = False


class Top(Document):
    class Settings:
        is_root = True


class Mid(Top):
    pass


class Leaf(Mid):
    class Settings:
        use_soft_delete = True


class Twig(Mid):
    pass


@pytest.fixture
async def database():
    async with init(
        Shape, Circle, Square, Cover, Lid, Box, Top, Mid, Leaf, Twig
    ) as database:
        yield database


@pytest.fixture
async def rows(database):
    await Circle(radius=1).insert()
    gone = await Circle(radius=2).insert()
    await gone.delete()
    await Square(side=3).insert()
    await Lid(n=1).insert()
    away = await Lid(n=2).insert()
    await away.delete()
    await Box(m=3).insert()


@pytest.fixture
async def tree(database):
    await Top().insert()
    await Mid().insert()
    await Leaf().insert()
    dead = await Leaf().insert()
    await dead.delete()
    await Twig().insert()


def kinds(items):
    return sorted(type(item).__name__ for item in items)


async def test_the_root_read_with_children_hides_the_rows_a_child_deleted(
    database,
    rows,
):
    found = await Shape.find(with_children=True).to_list()
    assert kinds(found) == ["Circle", "Square"]
    assert await Shape.find(with_children=True).count() == 2


async def test_find_one_with_children_hides_them_too(database, rows):
    assert await Shape.find_one({"radius": 2}, with_children=True) is None
    assert await Shape.find_one({"radius": 1}, with_children=True) is not None


async def test_with_deleted_shows_every_row(database, rows):
    found = await Shape.find(with_children=True, with_deleted=True).to_list()
    assert kinds(found) == ["Circle", "Circle", "Square"]


async def test_the_child_alone_reads_as_before(database, rows):
    assert [c.radius for c in await Circle.find().to_list()] == [1]
    assert await Circle.find(with_deleted=True).count() == 2


async def test_a_frame_of_the_root_hides_them_too(database, rows):
    found = await Frame(Shape).to_list()
    assert sorted(row["_class_id"] for row in found) == [
        "Shape.Circle",
        "Shape.Square",
    ]


async def test_a_root_with_soft_delete_and_a_child_without(database, rows):
    found = await Cover.find(with_children=True).to_list()
    assert kinds(found) == ["Box", "Lid"]
    assert [x.n for x in found if isinstance(x, Lid)] == [1]
    everything = await Cover.find(
        with_children=True, with_deleted=True
    ).to_list()
    assert kinds(everything) == ["Box", "Lid", "Lid"]


async def test_a_row_of_no_known_class_stays_visible(rows, database):
    await Shape.get_pymongo_collection().insert_one(
        {"_class_id": "Gone", "x": 1}
    )
    found = await Frame(Shape).to_list()
    assert "Gone" in [row["_class_id"] for row in found]


async def test_a_restore_through_a_root_with_soft_delete_skips_a_class_without(
    database,
    rows,
):
    result = await Cover.find(with_children=True, with_deleted=True).restore()
    assert result.matched_count == 1
    assert result.modified_count == 1
    raw_box = await Cover.get_pymongo_collection().find_one(
        {"_class_id": "Cover.Box"}
    )
    assert raw_box is not None
    assert "_deleted_at" not in raw_box
    found = await Cover.find(with_children=True).to_list()
    assert kinds(found) == ["Box", "Lid", "Lid"]


async def test_a_restore_through_a_root_leaves_a_row_of_no_known_class_marked(
    database,
    rows,
):
    await Cover.get_pymongo_collection().insert_one(
        {"_class_id": "Gone", "_deleted_at": 1}
    )
    await Cover.find(with_children=True, with_deleted=True).restore()
    stranger = await Cover.get_pymongo_collection().find_one(
        {"_class_id": "Gone"}
    )
    assert stranger["_deleted_at"] == 1


async def test_a_mid_level_read_shows_no_row_of_an_ancestor(database, tree):
    found = await Mid.find(with_children=True).to_list()
    assert kinds(found) == ["Leaf", "Mid", "Twig"]
    assert await Mid.find(with_children=True).count() == 3
    found_rows = await Frame(Mid).to_list()
    assert len(found_rows) == 3


async def test_the_root_read_sees_a_grandchild_that_deleted_its_rows(
    database, tree
):
    assert await Top.find(with_children=True).count() == 4
    assert await Top.find(with_children=True, with_deleted=True).count() == 5


async def test_a_root_find_does_not_show_a_row_of_no_known_class(
    database, rows
):
    await Shape.get_pymongo_collection().insert_one(
        {"_class_id": "Gone", "x": 1}
    )
    assert kinds(await Shape.find(with_children=True).to_list()) == [
        "Circle",
        "Square",
    ]


async def test_delete_through_the_root_leaves_rows_a_child_deleted(
    database, rows
):
    """A read does not show them, so a write by the same query does not
    reach them; `with_deleted=True` does."""
    await Shape.find(with_children=True).delete()
    assert await Circle.find(with_deleted=True).count() == 1  # the deleted one
    await Shape.find(with_children=True, with_deleted=True).delete()
    assert await Circle.find(with_deleted=True).count() == 0
