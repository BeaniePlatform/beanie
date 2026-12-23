"""A concat, join or lookup of a class of a family adds the rows of that class
and its children only, as `Frame(Child)` reads them (docs/frame/index.md "A
family of classes", docs/frame/join.md "Soft delete"): the whole family only
for the root, and the marked rows of a soft delete class only with
`with_deleted=True`."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Beast(Document):
    name: str
    owner: str = ""

    class Settings:
        is_root = True


class Wolf(Beast):
    pass


class Pup(Wolf):
    pass


class Fox(Beast):
    pass


class Herd(Document):
    name: str
    owner: str = ""

    class Settings:
        is_root = True
        use_soft_delete = True


class Stag(Herd):
    pass


class Owner(Document):
    key: str


class Pet(Document):
    """The empty root of two members that share one collection."""

    class Settings:
        is_root = True


class Tomcat(Pet):
    name: str
    owner: str = ""

    class Settings:
        class_value = "tomcat"


class Hound(Pet):
    name: str
    owner: str = ""

    class Settings:
        class_value = "hound"


@pytest.fixture
async def beasts():
    async with init(
        Beast, Wolf, Pup, Fox, Herd, Stag, Owner, Pet, Tomcat, Hound
    ) as database:
        await Herd(name="herd", owner="o").insert()
        await Stag(name="stag", owner="o").insert()
        gone = await Stag(name="gone", owner="o").insert()
        await gone.delete()
        await Beast(name="beast", owner="o").insert()
        await Wolf(name="wolf", owner="o").insert()
        await Pup(name="pup", owner="o").insert()
        await Fox(name="fox", owner="o").insert()
        await Owner(key="o").insert()
        for name in ("tom", "kit"):
            await Tomcat(name=name, owner="o").insert()
        for name in ("rex", "fido", "max"):
            await Hound(name=name, owner="o").insert()
        yield database


async def names(frame):
    return sorted(
        row["name"] for row in await frame.to_list() if "name" in row
    )


async def test_concat_of_a_child_adds_the_child_and_its_children_only(
    beasts,
):
    assert await names(Frame(Owner).concat(Wolf)) == ["pup", "wolf"]


async def test_concat_of_the_root_adds_the_whole_family(beasts):
    assert await names(Frame(Owner).concat(Beast)) == [
        "beast",
        "fox",
        "pup",
        "wolf",
    ]


async def test_join_of_a_child_joins_the_child_and_its_children_only(beasts):
    frame = Frame(Owner).join(Wolf, left_on="key", right_on="owner")
    rows = await frame.to_list()
    assert sorted(row["wolf"]["name"] for row in rows) == ["pup", "wolf"]


async def test_concat_of_a_soft_delete_child_hides_the_marked_rows(beasts):
    assert await names(Frame(Owner).concat(Stag)) == ["stag"]


async def test_concat_of_a_soft_delete_child_with_deleted_adds_the_marked_rows(
    beasts,
):
    frame = Frame(Owner).concat(Stag, with_deleted=True)
    assert await names(frame) == ["gone", "stag"]


async def test_join_of_a_soft_delete_child_follows_with_deleted(beasts):
    hidden = Frame(Owner).join(Stag, left_on="key", right_on="owner")
    shown = Frame(Owner).join(
        Stag, left_on="key", right_on="owner", with_deleted=True
    )
    assert sorted(r["stag"]["name"] for r in await hidden.to_list()) == [
        "stag"
    ]
    assert sorted(r["stag"]["name"] for r in await shown.to_list()) == [
        "gone",
        "stag",
    ]


def test_with_deleted_on_a_child_without_soft_delete_is_refused(beasts):
    with pytest.raises(QueryError, match="has no soft delete"):
        Frame(Owner).concat(Wolf, with_deleted=True)


async def test_lookup_of_a_child_lists_the_child_and_its_children_only(
    beasts,
):
    rows = (
        await Frame(Owner)
        .lookup(Wolf, left_on="key", right_on="owner")
        .to_list()
    )
    assert sorted(row["name"] for row in rows[0]["wolf"]) == ["pup", "wolf"]


async def test_lookup_of_a_soft_delete_child_follows_with_deleted(beasts):
    hidden = Frame(Owner).lookup(Stag, left_on="key", right_on="owner")
    shown = Frame(Owner).lookup(
        Stag, left_on="key", right_on="owner", with_deleted=True
    )
    assert [r["name"] for r in (await hidden.to_list())[0]["stag"]] == ["stag"]
    assert sorted(r["name"] for r in (await shown.to_list())[0]["stag"]) == [
        "gone",
        "stag",
    ]


async def test_concat_of_a_member_adds_its_own_rows_only(beasts):
    assert await names(Frame(Owner).concat(Tomcat)) == ["kit", "tom"]


async def test_join_of_a_member_joins_its_own_rows_only(beasts):
    rows = (
        await Frame(Owner)
        .join(Tomcat, left_on="key", right_on="owner")
        .to_list()
    )
    assert sorted(row["tomcat"]["name"] for row in rows) == ["kit", "tom"]


async def test_lookup_of_a_member_lists_its_own_rows_only(beasts):
    rows = (
        await Frame(Owner)
        .lookup(Tomcat, left_on="key", right_on="owner")
        .to_list()
    )
    assert sorted(row["name"] for row in rows[0]["tomcat"]) == ["kit", "tom"]
