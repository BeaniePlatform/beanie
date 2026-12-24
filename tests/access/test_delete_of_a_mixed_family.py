"""A family whose classes disagree on soft delete: a delete is permanent or not row by row, and never says otherwise."""

import datetime as dt
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pymongo import MongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import AccessError, PolicyError
from beanie.platform.access._policy import Policy
from beanie.platform.access._results import Way
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature

THEN = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


class Paper(Document):
    label: str

    class Settings:
        name = "mix_papers"
        is_root = True
        use_soft_delete = True


class Scrap(Paper):
    class Settings:
        use_soft_delete = False


class Tool(Document):
    label: str

    class Settings:
        name = "mix_tools"
        is_root = True


class Heirloom(Tool):
    class Settings:
        use_soft_delete = True


async def seed(db: AsyncDatabase[Any]) -> None:
    await init_on(db, Paper, Scrap, Tool, Heirloom)
    await Paper(label="kept").insert()
    await Scrap(label="scrap").insert()
    await Tool(label="saw").insert()
    await Heirloom(label="ring").insert()


@pytest.fixture
async def shelf() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mixed") as db:
        await seed(db)
        yield db


def service(
    db: AsyncDatabase[Any], *, allow_hard: bool = False
) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL, allow_hard_delete=allow_hard),
        models={"mix_papers": Paper, "mix_tools": Tool},
    )


async def rows(db: AsyncDatabase[Any], collection: str, **flt: Any) -> int:
    return await db[collection].count_documents(flt)


async def refused(
    db: AsyncDatabase[Any],
    collection: str,
    label: str,
    way: Way,
    *,
    dry_run: bool = False,
    allow_hard: bool = True,
) -> None:
    with pytest.raises(PolicyError, match="hard") as caught:
        await service(db, allow_hard=allow_hard).delete(
            collection, {"label": label}, way=way, dry_run=dry_run
        )
    assert caught.value.beanie_hint
    assert await rows(db, collection, label=label, _deleted_at=None) == 1


async def test_by_object_a_class_without_soft_delete_is_not_removed_as_marked(
    shelf: AsyncDatabase[Any],
) -> None:
    await refused(shelf, "mix_papers", "scrap", Way.OBJECT)


async def test_by_query_a_class_without_soft_delete_is_not_marked(
    shelf: AsyncDatabase[Any],
) -> None:
    await refused(shelf, "mix_papers", "scrap", Way.QUERY)


async def test_a_dry_run_says_the_same(shelf: AsyncDatabase[Any]) -> None:
    await refused(shelf, "mix_papers", "scrap", Way.OBJECT, dry_run=True)


async def test_by_query_a_soft_class_under_a_plain_root_is_not_removed(
    shelf: AsyncDatabase[Any],
) -> None:
    await refused(shelf, "mix_tools", "ring", Way.QUERY, allow_hard=False)


async def test_a_hard_delete_of_it_needs_the_server_flag(
    shelf: AsyncDatabase[Any],
) -> None:
    with pytest.raises(PolicyError, match="allow_hard_delete"):
        await service(shelf).delete("mix_tools", {"label": "ring"}, hard=True)
    with pytest.raises(PolicyError, match="allow_hard_delete"):
        await service(shelf).delete(
            "mix_papers", {"label": "scrap"}, hard=True, way=Way.OBJECT
        )
    assert await rows(shelf, "mix_tools", label="ring") == 1
    assert await rows(shelf, "mix_papers", label="scrap") == 1


async def test_an_already_marked_one_needs_the_server_flag_too(
    shelf: AsyncDatabase[Any],
) -> None:
    await service(shelf).delete("mix_tools", {"label": "ring"}, way=Way.OBJECT)
    with pytest.raises(PolicyError, match="allow_hard_delete"):
        await service(shelf).delete("mix_tools", {"label": "ring"}, hard=True)
    assert await rows(shelf, "mix_tools", label="ring") == 1


async def test_with_the_server_flag_a_hard_delete_removes_it(
    shelf: AsyncDatabase[Any],
) -> None:
    allowed = service(shelf, allow_hard=True)
    for way, collection, label in (
        (Way.OBJECT, "mix_papers", "scrap"),
        (Way.QUERY, "mix_tools", "ring"),
    ):
        result = await allowed.delete(
            collection, {"label": label}, hard=True, way=way
        )
        assert result.affected == 1
        assert await rows(shelf, collection, label=label) == 0


async def test_the_other_classes_delete_as_before(
    shelf: AsyncDatabase[Any],
) -> None:
    plain = service(shelf)
    marked = await plain.delete("mix_papers", {"label": "kept"})
    removed = await plain.delete("mix_tools", {"label": "saw"})
    assert (marked.affected, removed.affected) == (1, 1)
    assert await rows(shelf, "mix_papers", label="kept") == 1
    assert await rows(shelf, "mix_papers", label="kept", _deleted_at=None) == 0
    assert await rows(shelf, "mix_tools", label="saw") == 0


async def test_by_object_a_soft_class_under_a_plain_root_is_only_marked(
    shelf: AsyncDatabase[Any],
) -> None:
    result = await service(shelf).delete(
        "mix_tools", {"label": "ring"}, way=Way.OBJECT
    )
    assert result.affected == 1
    assert await rows(shelf, "mix_tools", label="ring") == 1
    assert await rows(shelf, "mix_tools", label="ring", _deleted_at=None) == 0


class Arrival(monitoring.CommandListener):
    """After the count of what a delete would touch, a document of the class
    without soft delete starts to match the filter."""

    def __init__(self, collection: str, arrive: Callable[[], None]) -> None:
        self._collection = collection
        self._arrive = arrive
        self._counting: set[int] = set()
        self.armed = False
        self.fired = False

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        command = event.command
        if (
            self.armed
            and command.get("aggregate") == self._collection
            and any("$limit" in stage for stage in command["pipeline"])
        ):
            self._counting.add(event.request_id)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        if event.request_id in self._counting and not self.fired:
            self.fired = True
            self._arrive()

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def late_arrival_survives(
    collection: str,
    class_id: str,
    label: str,
    way: Way,
    *,
    hard: bool = False,
    marked: bool = False,
) -> None:
    client: MongoClient[Any] = MongoClient(server_dsn())
    names: list[str] = []
    late: dict[str, Any] = {"_class_id": class_id, "label": label}
    if marked:
        late["_deleted_at"] = THEN

    def arrive() -> None:
        client[names[0]][collection].insert_one(dict(late))

    arrival = Arrival(collection, arrive)
    try:
        async with scratch_database("mixed", listeners=[arrival]) as db:
            names.append(db.name)
            await seed(db)
            arrival.armed = True
            await service(db).delete(
                collection, {"label": label}, many=True, way=way, hard=hard
            )
            assert arrival.fired
            assert await rows(db, collection, **late) == 1
    finally:
        client.close()


async def test_a_document_of_that_class_that_arrives_later_is_left_alone() -> (
    None
):
    await late_arrival_survives(
        "mix_papers", "Paper.Scrap", "kept", Way.OBJECT
    )


async def test_without_the_flag_a_late_soft_one_survives_a_hard_delete_by_query() -> (
    None
):
    await late_arrival_survives(
        "mix_tools", "Tool.Heirloom", "saw", Way.QUERY, hard=True
    )


async def test_without_the_flag_a_late_soft_one_survives_a_hard_delete_by_object() -> (
    None
):
    await late_arrival_survives(
        "mix_tools", "Tool.Heirloom", "saw", Way.OBJECT, hard=True
    )


async def test_without_the_flag_a_late_marked_one_survives_a_hard_delete() -> (
    None
):
    await late_arrival_survives(
        "mix_tools",
        "Tool.Heirloom",
        "saw",
        Way.QUERY,
        hard=True,
        marked=True,
    )


async def test_writing_the_mark_of_a_soft_class_under_a_plain_root_needs_delete(
    shelf: AsyncDatabase[Any],
) -> None:
    editor = DataService(
        shelf, Policy(mode=Mode.NO_DELETE), models={"mix_tools": Tool}
    )
    with pytest.raises(AccessError):
        await editor.update(
            "mix_tools", {"label": "ring"}, {"$set": {"_deleted_at": THEN}}
        )
    assert await rows(shelf, "mix_tools", label="ring", _deleted_at=None) == 1
