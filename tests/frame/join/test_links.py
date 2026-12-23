"""A Frame of a model opens its links where a step needs them (docs/frame/join.md
"Links", docs/frame/index.md "Soft delete"). `Window.lock` is a `Link[Lock]`,
`Door.locks` is a list of links. A step that reads inside a link (`"lock.code"`)
or a result that returns the link whole gets the linked document; `count()` or
a grouping by the link itself does not pay for a lookup. `links=False` leaves
the link as it is stored. A link target that is soft deleted stays out unless
the query asks for the marked rows."""

import json

import pytest
from bson import DBRef

from beanie import Document, agg
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Lock(Document):
    code: int


class Window(Document):
    width: int
    height: int
    lock: Link[Lock] | None = None


class Door(Document):
    size: int = 10
    locks: list[Link[Lock]] | None = None


class MarkTarget(Document):
    code: int = 0

    class Settings:
        use_soft_delete = True


class MarkOwner(Document):
    name: str = ""
    seal: Link[MarkTarget] | None = None


@pytest.fixture
async def database():
    async with init(Lock, Window, Door, MarkTarget, MarkOwner) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def plain(rows):
    return [{k: v for k, v in row.items() if k != "_id"} for row in rows]


def lookups(frame):
    return [s for s in stages(frame) if "$lookup" in s]


def test_reading_inside_a_link_opens_it(database):
    frame = Frame(Window).select("width", "lock.code")
    found = lookups(frame)
    assert len(found) == 1
    assert found[0]["$lookup"]["from"] == Lock.beanie_model.collection_name
    assert stages(frame)[-1] == {"$project": {"width": 1, "lock.code": 1}}


def test_a_filter_inside_a_link_opens_it_before_the_match(database):
    frame = Frame(Window).filter({"lock.code": 7})
    names = [next(iter(s)) for s in stages(frame)]
    assert names.index("$lookup") < names.index("$match")


def test_a_filter_before_the_read_stays_before_the_lookup(database):
    frame = Frame(Window).filter(Window.width > 1).select("width", "lock.code")
    names = [next(iter(s)) for s in stages(frame)]
    assert names.index("$match") < names.index("$lookup")


def test_the_whole_result_opens_the_links(database):
    assert len(lookups(Frame(Window))) == 1


def test_count_does_not_open_a_link(database):
    assert lookups(Frame(Window).count("n")) == []


def test_a_select_without_the_link_does_not_open_it(database):
    assert lookups(Frame(Window).select("width", "height")) == []


def test_a_grouping_by_the_link_itself_does_not_open_it(database):
    frame = Frame(Window).group_by(Window.lock).agg(n=agg.Count())
    assert lookups(frame) == []


def test_links_false_keeps_the_link_as_stored(database):
    frame = Frame(Window, links=False).select("width", "lock")
    assert lookups(frame) == []


def test_a_link_is_opened_once(database):
    frame = Frame(Window).select("width", "lock.code").filter({"lock.code": 7})
    assert len(lookups(frame)) == 1


def test_find_with_fetch_links_does_not_open_twice(database):
    frame = Window.find(fetch_links=True).frame()
    assert len(lookups(frame)) == 1


async def test_a_link_comes_back_as_the_document(database):
    lock = await Lock(code=7).insert()
    await Window(width=1, height=2, lock=lock).insert()
    rows = await Frame(Window).select("width", "lock.code").to_list()
    assert plain(rows) == [{"width": 1, "lock": {"code": 7}}]


async def test_the_whole_result_has_the_linked_document(database):
    lock = await Lock(code=7).insert()
    await Window(width=1, height=2, lock=lock).insert()
    (row,) = await Frame(Window).to_list()
    assert row["lock"]["code"] == 7


async def test_a_row_without_a_link_stays(database):
    await Window(width=1, height=2, lock=None).insert()
    rows = await Frame(Window).select("width", "lock.code").to_list()
    assert plain(rows) == [{"width": 1}]


async def test_a_filter_inside_a_link_finds_the_row(database):
    first = await Lock(code=7).insert()
    second = await Lock(code=8).insert()
    await Window(width=1, height=2, lock=first).insert()
    await Window(width=3, height=4, lock=second).insert()
    rows = (
        await Frame(Window).filter({"lock.code": 8}).select("width").to_list()
    )
    assert plain(rows) == [{"width": 3}]


async def test_a_list_of_links_comes_back_as_a_list_of_documents(database):
    first = await Lock(code=1).insert()
    second = await Lock(code=2).insert()
    await Door(size=5, locks=[first, second]).insert()
    (row,) = await Frame(Door).select("size", "locks.code").to_list()
    # the order is the one of the collection, not of the list of links
    assert sorted(item["code"] for item in row["locks"]) == [1, 2]
    assert row["size"] == 5


async def test_links_false_returns_the_stored_reference(database):
    lock = await Lock(code=7).insert()
    await Window(width=1, height=2, lock=lock).insert()
    rows = await Frame(Window, links=False).select("width", "lock").to_list()
    assert rows[0]["lock"].id == lock.id


async def test_a_grouping_by_the_link_groups_by_the_reference(database):
    lock = await Lock(code=7).insert()
    await Window(width=1, height=2, lock=lock).insert()
    await Window(width=3, height=4, lock=lock).insert()
    rows = (
        await Frame(Window).group_by(Window.lock).agg(n=agg.Count()).to_list()
    )
    assert [row["n"] for row in rows] == [2]


@pytest.fixture
async def marked_owners(database):
    """Owner a points to a live target, owner b to a marked one."""
    live = await MarkTarget(code=1).insert()
    gone = await MarkTarget(code=2).insert()
    await gone.delete()
    await MarkOwner(name="a", seal=live).insert()
    await MarkOwner(name="b", seal=gone).insert()


def seal_lookup(frame):
    (found,) = [
        stage
        for stage in lookups(frame)
        if stage["$lookup"]["from"] == MarkTarget.beanie_model.collection_name
    ]
    return found


def by_name(rows):
    return {row["name"]: row for row in rows}


def test_the_lookup_of_a_soft_delete_target_leaves_marked_rows_out(database):
    found = seal_lookup(Frame(MarkOwner))
    assert found["$lookup"]["pipeline"] == [{"$match": {"_deleted_at": None}}]


def test_the_lookup_of_a_plain_target_has_no_filter(database):
    (found,) = lookups(Frame(Window).select("width", "lock.code"))
    assert "pipeline" not in found["$lookup"]


def test_a_query_that_asks_for_marked_documents_has_no_filter_in_the_lookup(
    database,
):
    frame = MarkOwner.find(with_deleted=True).frame()
    found = seal_lookup(frame)
    assert "pipeline" not in found["$lookup"]


async def test_a_marked_target_is_hidden_by_default(database, marked_owners):
    rows = by_name(await Frame(MarkOwner).to_list())
    assert rows["a"]["seal"]["code"] == 1
    # the link stays as stored: a reference, not the document
    assert isinstance(rows["b"]["seal"], DBRef)


async def test_a_marked_target_is_hidden_when_a_step_reads_inside_the_link(
    database,
    marked_owners,
):
    rows = by_name(
        await Frame(MarkOwner).select("name", "seal.code").to_list()
    )
    assert rows["a"]["seal"] == {"code": 1}
    assert "code" not in rows["b"].get("seal", {})


async def test_find_that_asks_for_marked_documents_shows_the_target(
    database,
    marked_owners,
):
    rows = by_name(await MarkOwner.find(with_deleted=True).frame().to_list())
    assert rows["a"]["seal"]["code"] == 1
    assert rows["b"]["seal"]["code"] == 2
    assert rows["b"]["seal"]["_deleted_at"] is not None


async def test_find_with_fetch_links_follows_with_deleted(
    database, marked_owners
):
    shown = by_name(
        await MarkOwner.find(with_deleted=True, fetch_links=True)
        .frame()
        .to_list()
    )
    hidden = by_name(await MarkOwner.find(fetch_links=True).frame().to_list())
    assert shown["b"]["seal"]["code"] == 2
    assert not isinstance(hidden["b"]["seal"], dict)


async def test_find_without_the_flag_hides_the_target(database, marked_owners):
    rows = by_name(await MarkOwner.find().frame().to_list())
    assert rows["a"]["seal"]["code"] == 1
    assert not isinstance(rows["b"]["seal"], dict)
