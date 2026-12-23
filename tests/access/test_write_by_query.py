"""A write of the data service is a call on the model.

Update, delete and restore by query, insert through the model; a collection
without a model is refused.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from bson import Binary
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.actions import Insert, Update, before_event
from beanie.exceptions import ExpectedCountError, PolicyError
from beanie.platform.access import AccessRole, Collections, describe_error
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

RAN: list[str] = []
SERVICE = "_beanie_admin"
FORGED = "11111111-1111-4111-8111-111111111111"


class Shelf(Document):
    label: str
    qty: int = 0
    kind: str = "plain"

    class Settings:
        name = "wbq_shelf"
        use_revision = True
        use_soft_delete = True

    @before_event(Insert, Update)
    def noted(self) -> None:
        RAN.append("hook")


class Plain(Document):
    label: str

    class Settings:
        name = "wbq_plain"


class Wide(Document):
    a: int
    b: int
    c: int
    d: int
    e: int
    f: int
    g: int

    class Settings:
        name = "wbq_wide"


@pytest.fixture
async def env() -> AsyncIterator[tuple[AsyncDatabase[Any], DataService]]:
    RAN.clear()
    async with scratch_database("wbq") as db:
        await init_on(db, Shelf, Plain, Wide)
        await db["wbq_bare"].insert_one({"label": "a"})
        service = DataService(
            db,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            journal=Journal(db),
            models={
                "wbq_shelf": Shelf,
                "wbq_plain": Plain,
                "wbq_wide": Wide,
            },
        )
        yield db, service


def _only(rights: set[Right], collection: str) -> Policy:
    return Policy(
        mode=Mode.FULL,
        person=effective(
            [
                AccessRole(
                    name="limited",
                    mode=Mode.FULL,
                    collections=Collections.SELECTED,
                    select=(Name(collection),),
                    rights=rights,
                )
            ]
        ),
    )


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.insert("wbq_bare", [{"label": "b"}]),
        lambda s: s.update("wbq_bare", {"label": "a"}, {"$set": {"x": 1}}),
        lambda s: s.delete("wbq_bare", {"label": "a"}),
        lambda s: s.delete("wbq_bare", {"label": "a"}, hard=True),
        lambda s: s.restore("wbq_bare", {"label": "a"}),
    ],
    ids=["insert", "update", "delete", "hard-delete", "restore"],
)
async def test_a_collection_without_a_model_is_refused_and_untouched(
    env: tuple[AsyncDatabase[Any], DataService],
    call: Callable[[DataService], Awaitable[Any]],
) -> None:
    db, service = env
    with pytest.raises(PolicyError, match="wbq_bare") as caught:
        await call(service)
    assert "no model" in str(caught.value)
    assert caught.value.beanie_hint
    assert "beanie generate" in caught.value.beanie_hint
    assert [row async for row in db["wbq_bare"].find({}, {"_id": 0})] == [
        {"label": "a"}
    ]
    assert (
        await db[journal_collection(SERVICE)].count_documents(
            {"security": False}
        )
        == 0
    )


async def test_update_by_query_bumps_the_revision_and_runs_no_hook(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    first = await Shelf(label="a").insert()
    stored = await db["wbq_shelf"].find_one({"_id": first.id})
    assert stored is not None
    before = stored["_revision_id"]
    RAN.clear()
    done = await service.update(
        "wbq_shelf", {"label": "a"}, {"$set": {"qty": 3}}
    )
    assert (done.matched, done.affected) == (1, 1)
    row = await db["wbq_shelf"].find_one({"_id": first.id})
    assert row is not None
    assert row["qty"] == 3
    assert row["_revision_id"] != before
    assert RAN == []


async def test_a_write_over_the_cap_is_refused_and_a_dry_run_counts(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await db["wbq_shelf"].insert_many(
        [{"label": f"r{i}", "kind": "bulk"} for i in range(101)]
    )
    with pytest.raises(PolicyError, match="100") as caught:
        await service.update(
            "wbq_shelf",
            {"kind": "bulk"},
            {"$set": {"qty": 1}},
            many=True,
        )
    assert caught.value.beanie_hint
    assert await db["wbq_shelf"].count_documents({"qty": 1}) == 0
    few = await service.update(
        "wbq_shelf",
        {"label": {"$in": ["r1", "r2", "r3"]}},
        {"$set": {"qty": 1}},
        many=True,
        dry_run=True,
    )
    assert few.dry_run is True
    assert few.matched == 3
    assert few.affected == 0
    assert len(few.ids) == 3
    with pytest.raises(ExpectedCountError):
        await service.update(
            "wbq_shelf",
            {"label": {"$in": ["r1", "r2", "r3"]}},
            {"$set": {"qty": 1}},
            many=True,
            expected_count=2,
        )
    assert await db["wbq_shelf"].count_documents({"qty": 1}) == 0


async def test_a_restore_of_several_rows_needs_many(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    for name in ("p", "q"):
        await Shelf(label=name, kind="pair").insert()
    await service.delete("wbq_shelf", {"kind": "pair"}, many=True)
    with pytest.raises(PolicyError, match="matches 2") as caught:
        await service.restore("wbq_shelf", {"kind": "pair"})
    assert caught.value.beanie_hint
    assert await db["wbq_shelf"].count_documents({"_deleted_at": None}) == 0


async def test_an_unbounded_policy_writes_past_the_cap(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await db["wbq_shelf"].insert_many(
        [{"label": f"u{i}", "kind": "wide"} for i in range(101)]
    )
    open_service = DataService(
        db,
        Policy(mode=Mode.FULL, allow_unbounded_write=True),
        models=service.models,
    )
    done = await open_service.update(
        "wbq_shelf", {"kind": "wide"}, {"$set": {"qty": 5}}, many=True
    )
    assert (done.matched, done.affected) == (101, 101)


async def test_the_journal_names_the_ids_of_every_by_query_write(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Shelf(label="j").insert()
    await service.update("wbq_shelf", {"label": "j"}, {"$set": {"qty": 1}})
    await service.delete("wbq_shelf", {"label": "j"})
    await service.restore("wbq_shelf", {"label": "j"})
    rows = [
        row
        async for row in db[journal_collection(SERVICE)]
        .find({"security": False})
        .sort("_id")
    ]
    assert [row["action"] for row in rows] == ["update", "delete", "restore"]
    for row in rows:
        assert row["doc_ids"] == [doc.id]
        assert row["status"] == "done"


async def test_restore_brings_marked_rows_back_with_a_new_revision(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    gone = await Shelf(label="g").insert()
    await Shelf(label="live").insert()
    await service.delete("wbq_shelf", {"label": "g"})
    marked = await db["wbq_shelf"].find_one({"_id": gone.id})
    assert marked is not None
    assert marked["_deleted_at"] is not None
    shown = await service.restore(
        "wbq_shelf", {"label": {"$in": ["g", "live"]}}, many=True, dry_run=True
    )
    assert shown.matched == 1
    assert shown.ids == [gone.id]
    RAN.clear()
    back = await service.restore("wbq_shelf", {"label": "g"})
    assert (back.matched, back.affected) == (1, 1)
    row = await db["wbq_shelf"].find_one({"_id": gone.id})
    assert row is not None
    assert row["_deleted_at"] is None
    assert row["_revision_id"] != marked["_revision_id"]
    assert RAN == []


async def test_restore_needs_the_delete_right_and_a_soft_delete_model(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Shelf(label="g").insert()
    await service.delete("wbq_shelf", {"label": "g"})
    editor = DataService(
        db,
        _only({Right.READ, Right.EDIT}, "wbq_shelf"),
        models={"wbq_shelf": Shelf},
    )
    with pytest.raises(PolicyError, match="Delete") as caught:
        await editor.restore("wbq_shelf", {"label": "g"})
    assert caught.value.beanie_hint
    await Plain(label="p").insert()
    with pytest.raises(Exception, match="soft delete") as plain:
        await service.restore("wbq_plain", {"label": "p"})
    assert getattr(plain.value, "beanie_hint", None)


async def test_insert_builds_the_model_and_runs_no_hook(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    with pytest.raises(PolicyError, match="revision") as forged:
        await service.insert(
            "wbq_shelf",
            [{"label": "n", "_revision_id": FORGED}],
        )
    assert forged.value.beanie_hint  # S3-033: a forged revision is refused
    assert await db["wbq_shelf"].count_documents({}) == 0
    done = await service.insert("wbq_shelf", [{"label": "n"}])
    assert done.affected == 1
    row = await db["wbq_shelf"].find_one({"_id": done.ids[0]})
    assert row is not None
    assert row["kind"] == "plain"  # the default of the model is stored
    assert row["qty"] == 0
    assert row["_revision_id"] != Binary.from_uuid(uuid.UUID(FORGED))
    assert row["_revision_id"] is not None
    assert RAN == []
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert entry["doc_ids"] == done.ids


async def test_insert_checks_the_model_types(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    audit = MemoryAudit()
    audited = DataService(
        db,
        Policy(mode=Mode.FULL),
        audit=audit,
        models=service.models,
    )
    with pytest.raises(ValidationError, match="qty") as refused:
        await audited.insert("wbq_shelf", [{"label": "n", "qty": "many"}])
    text = describe_error(refused.value)
    assert "qty" in text
    assert "many" not in text
    assert "more" not in text
    event = audit.events[-1]
    assert event.ok is False
    assert event.error is not None
    assert "qty" in event.error
    assert "many" not in event.error
    with pytest.raises(ValidationError) as wide:
        await service.insert("wbq_wide", [{name: "x" for name in "abcdefg"}])
    assert "and 2 more" in describe_error(wide.value)
    assert "input_value" not in describe_error(wide.value)
    with pytest.raises(ValidationError) as five:
        await service.insert(
            "wbq_wide", [{"a": 1, "b": 2, **{n: "x" for n in "cdefg"}}]
        )
    assert "more" not in describe_error(five.value)
    assert await db["wbq_shelf"].count_documents({}) == 0


async def test_a_born_marked_insert_needs_the_delete_right(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    marked = {
        "label": "m",
        "_deleted_at": {
            "$date": dt.datetime(2026, 1, 1, tzinfo=dt.UTC).isoformat()
        },
    }
    adder = DataService(
        db,
        _only({Right.READ, Right.CREATE}, "wbq_shelf"),
        models={"wbq_shelf": Shelf},
    )
    with pytest.raises(PolicyError, match="Delete") as caught:
        await adder.insert("wbq_shelf", [marked])
    assert caught.value.beanie_hint
    assert await db["wbq_shelf"].count_documents({}) == 0
    await adder.insert("wbq_shelf", [{"label": "live"}])
    assert await db["wbq_shelf"].count_documents({}) == 1
    both = DataService(
        db,
        _only({Right.READ, Right.CREATE, Right.DELETE}, "wbq_shelf"),
        models={"wbq_shelf": Shelf},
    )
    await both.insert("wbq_shelf", [marked])
    assert await db["wbq_shelf"].count_documents({}) == 2
