"""A write by object goes through the instances of the model.

Insert, change, delete and restore load the documents as objects and write
them with the calls of the model, so the hooks of the model run, the model
validates as its own settings say and a stale revision is refused. A
collection with `run_hooks` off skips the hooks. The guards (caps, expected count, dry run, journal) are the ones of the
write by query.
"""

from __future__ import annotations

import datetime
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie import Document
from beanie._modes import Mode, Way
from beanie.actions import (
    Delete,
    Insert,
    Restore,
    Save,
    SaveChanges,
    before_event,
)
from beanie.exceptions import (
    AccessError,
    ExpectedCountError,
    ExternalError,
    HookError,
    PolicyError,
    RevisionChangedError,
    StateError,
    StoredValueError,
    UsageError,
)
from beanie.platform.access import describe_error
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

RAN: list[str] = []
SERVICE = "_beanie_admin"


class Ticket(Document):
    title: str
    qty: int = 0

    class Settings:
        name = "wbo_ticket"
        use_revision = True
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert)
    def on_insert(self) -> None:
        RAN.append("insert")

    @before_event(SaveChanges)
    def on_change(self) -> None:
        RAN.append("change")

    @before_event(Delete)
    def on_delete(self) -> None:
        RAN.append("delete")

    @before_event(Restore)
    def on_restore(self) -> None:
        RAN.append("restore")


class Checked(Document):
    qty: int = 0

    class Settings:
        name = "wbo_checked"
        use_state_management = True
        validate_on_save = True


class Plain(Document):
    """No state management: a change writes only changed fields with Save hooks."""

    label: str
    qty: int = 0
    note: str | None = None

    class Settings:
        name = "wbo_plain"
        use_revision = True
        validate_on_save = True

    @before_event(Save)
    def on_save(self) -> None:
        RAN.append("save")

    @before_event(SaveChanges)
    def on_save_changes(self) -> None:
        RAN.append("save_changes")


class Racing_(Document):
    """No state management, and the row moves between the load and the save."""

    n: int = 0

    class Settings:
        name = "wbo_racing_plain"
        use_revision = True

    @before_event(Save)
    async def race(self) -> None:
        await Racing_.find({"_id": self.id}).update({"$set": {"n": 99}})


class Refusing(Document):
    label: str

    class Settings:
        name = "wbo_refusing"
        use_state_management = True

    @before_event(SaveChanges)
    def refuse(self) -> None:
        raise ValueError("the stock is closed")


class _Strict(BaseModel):
    n: int


def _refuse_with_validation() -> None:
    _Strict.model_validate({"n": "secret-text"})


def _refuse_with_beanie() -> None:
    raise UsageError("secret-text", hint="a hint")


def _refuse_with_driver() -> None:
    raise PyMongoError("secret-text")


class HookValidation(Document):
    label: str

    class Settings:
        name = "wbo_hook_validation"
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert, SaveChanges, Delete, Restore)
    def refuse(self) -> None:
        _refuse_with_validation()


class HookBeanie(Document):
    label: str

    class Settings:
        name = "wbo_hook_beanie"
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert, SaveChanges, Delete, Restore)
    def refuse(self) -> None:
        _refuse_with_beanie()


class HookDriver(Document):
    label: str

    class Settings:
        name = "wbo_hook_driver"
        use_state_management = True
        use_soft_delete = True

    @before_event(Insert, SaveChanges, Delete, Restore)
    def refuse(self) -> None:
        _refuse_with_driver()


class Racing(Document):
    n: int = 0

    class Settings:
        name = "wbo_racing"
        use_revision = True
        use_state_management = True

    @before_event(SaveChanges)
    async def race(self) -> None:
        # someone else writes the row between the load and the save
        await Racing.find({"_id": self.id}).update({"$set": {"n": 99}})


class Vanishing(Document):
    n: int = 0

    class Settings:
        name = "wbo_vanishing"
        use_state_management = True

    @before_event(SaveChanges)
    async def vanish(self) -> None:
        # someone else deletes the row between the load and the save
        await Vanishing.find({"_id": self.id}).delete()


class Drifted(Document):
    n: int = 0

    class Settings:
        name = "wbo_drifted"
        use_state_management = True
        validate_on_save = False


class Loose(Document):
    name: str = ""

    class Settings:
        name = "wbo_loose"
        use_state_management = True


class Open(Document):
    model_config = ConfigDict(extra="allow")
    label: str = ""

    class Settings:
        name = "wbo_open"
        use_state_management = True

    @property
    def shout(self) -> str:
        return self.label.upper()

    @shout.setter
    def shout(self, value: str) -> None:
        RAN.append("setter")


class Aliased(Document):
    weight: int = Field(0, alias="w")
    code: str = Field("x", frozen=True)
    hidden: str = Field("", exclude=True)

    class Settings:
        name = "wbo_aliased"
        use_state_management = True


class Fragile(Document):
    title: str

    class Settings:
        name = "wbo_fragile"
        use_state_management = True
        use_soft_delete = True

    @before_event(Delete, Restore)
    def refuse_bad(self) -> None:
        if self.title == "bad":
            raise ValueError("bad title")


class Cached(Document):
    n: int = 0

    class Settings:
        name = "wbo_cached"
        use_state_management = True
        use_cache = True
        cache_expiration_time = datetime.timedelta(seconds=60)


class Leaky(Document):
    label: str

    class Settings:
        name = "wbo_leaky"
        use_state_management = True

    @before_event(SaveChanges)
    def leak(self) -> None:
        raise ValueError("password=hunter2")


class Breaking(Document):
    label: str

    class Settings:
        name = "wbo_breaking"
        use_state_management = True
        validate_on_save = True

    @model_validator(mode="after")
    def check(self) -> Breaking:
        if self.label == "boom":
            raise RuntimeError("validator secret-text")
        return self


MODELS = {
    "wbo_ticket": Ticket,
    "wbo_checked": Checked,
    "wbo_plain": Plain,
    "wbo_racing_plain": Racing_,
    "wbo_refusing": Refusing,
    "wbo_racing": Racing,
    "wbo_vanishing": Vanishing,
    "wbo_drifted": Drifted,
    "wbo_loose": Loose,
    "wbo_open": Open,
    "wbo_aliased": Aliased,
    "wbo_fragile": Fragile,
    "wbo_cached": Cached,
    "wbo_leaky": Leaky,
    "wbo_breaking": Breaking,
    "wbo_hook_validation": HookValidation,
    "wbo_hook_beanie": HookBeanie,
    "wbo_hook_driver": HookDriver,
}


@pytest.fixture
async def env() -> AsyncIterator[tuple[AsyncDatabase[Any], DataService]]:
    RAN.clear()
    async with scratch_database("wbo") as db:
        await init_on(
            db,
            Ticket,
            Checked,
            Plain,
            Racing_,
            Refusing,
            Racing,
            Vanishing,
            Drifted,
            Loose,
            Open,
            Aliased,
            Fragile,
            Cached,
            Leaky,
            Breaking,
            HookValidation,
            HookBeanie,
            HookDriver,
        )
        service = DataService(
            db,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            journal=Journal(db),
            audit=MemoryAudit(),
            models=MODELS,
            run_hooks=set(MODELS),
        )
        yield db, service


async def test_a_change_by_object_runs_the_hook_and_by_query_does_not(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Ticket(title="a").insert()
    RAN.clear()
    by_query = await service.update(
        "wbo_ticket", {"title": "a"}, {"$set": {"qty": 1}}
    )
    assert by_query.affected == 1
    assert RAN == []
    by_object = await service.change("wbo_ticket", {"title": "a"}, {"qty": 2})
    assert (by_object.matched, by_object.affected) == (1, 1)
    assert by_object.way is Way.OBJECT
    assert RAN == ["change"]
    row = await db["wbo_ticket"].find_one({"_id": doc.id})
    assert row is not None
    assert row["qty"] == 2


async def test_the_answer_of_each_way_says_which_way_ran(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="a").insert()
    query = await service.update(
        "wbo_ticket", {"title": "a"}, {"$set": {"qty": 1}}
    )
    assert query.way is Way.QUERY
    assert any("did not run" in note for note in query.notes)
    obj = await service.change("wbo_ticket", {"title": "a"}, {"qty": 3})
    assert obj.way is Way.OBJECT
    assert not any("did not run" in note for note in obj.notes)


async def test_delete_and_restore_by_object_run_their_hooks(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Ticket(title="d").insert()
    RAN.clear()
    gone = await service.delete("wbo_ticket", {"title": "d"}, way=Way.OBJECT)
    assert (gone.matched, gone.affected) == (1, 1)
    assert RAN == ["delete"]
    marked = await db["wbo_ticket"].find_one({"_id": doc.id})
    assert marked is not None
    assert marked["_deleted_at"] is not None
    back = await service.restore("wbo_ticket", {"title": "d"}, way=Way.OBJECT)
    assert (back.matched, back.affected) == (1, 1)
    assert RAN == ["delete", "restore"]
    row = await db["wbo_ticket"].find_one({"_id": doc.id})
    assert row is not None
    assert row["_deleted_at"] is None


async def test_a_hard_delete_by_object_removes_the_row(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Ticket(title="h").insert()
    done = await service.delete(
        "wbo_ticket", {"title": "h"}, way=Way.OBJECT, hard=True
    )
    assert done.affected == 1
    assert await db["wbo_ticket"].count_documents({}) == 0


async def test_insert_runs_the_hook_only_when_run_hooks_is_on(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, on = env
    done = await on.insert("wbo_ticket", [{"title": "n"}])
    assert done.affected == 1
    assert RAN == ["insert"]
    off = DataService(db, Policy(mode=Mode.FULL), models=MODELS)
    RAN.clear()
    await off.insert("wbo_ticket", [{"title": "m"}])
    assert RAN == []
    with pytest.raises(ValidationError, match="qty"):
        await off.insert("wbo_ticket", [{"title": "m", "qty": "many"}])


async def test_a_way_by_object_where_run_hooks_is_off_skips_the_hooks(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    doc = await Ticket(title="x").insert()
    off = DataService(
        db, Policy(mode=Mode.FULL, allow_hard_delete=True), models=MODELS
    )
    RAN.clear()
    changed = await off.change("wbo_ticket", {"title": "x"}, {"qty": 1})
    assert (changed.matched, changed.affected) == (1, 1)
    assert changed.way is Way.OBJECT
    assert any("hooks did not run" in note for note in changed.notes)
    gone = await off.delete("wbo_ticket", {"title": "x"}, way=Way.OBJECT)
    assert gone.affected == 1
    assert any("hooks did not run" in note for note in gone.notes)
    back = await off.restore("wbo_ticket", {"title": "x"}, way=Way.OBJECT)
    assert back.affected == 1
    assert any("hooks did not run" in note for note in back.notes)
    assert RAN == []
    row = await db["wbo_ticket"].find_one({"_id": doc.id})
    assert row is not None
    assert (row["qty"], row["_deleted_at"]) == (1, None)
    hard = await off.delete(
        "wbo_ticket", {"title": "x"}, way=Way.OBJECT, hard=True
    )
    assert hard.affected == 1
    assert RAN == []
    assert await db["wbo_ticket"].count_documents({}) == 0


async def test_the_guards_hold_where_run_hooks_is_off(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    for n in range(3):
        await Ticket(title=f"g{n}", qty=7).insert()
    off = DataService(
        db, Policy(mode=Mode.FULL), journal=Journal(db), models=MODELS
    )
    RAN.clear()
    with pytest.raises(ExpectedCountError):
        await off.change(
            "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, expected_count=2
        )
    plan = await off.change(
        "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, dry_run=True
    )
    assert (plan.matched, plan.affected, plan.dry_run) == (3, 0, True)
    assert await db["wbo_ticket"].count_documents({"qty": 7}) == 3
    done = await off.change(
        "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, expected_count=3
    )
    assert done.affected == 3
    assert RAN == []
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False, "action": "change"}
        )
    ]
    assert entry["status"] == "done"
    assert entry["affected"] == 3
    assert entry["detail"]["way"] == "object"


async def test_a_change_by_object_where_run_hooks_is_off_still_validates(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    await Checked(qty=1).insert()
    off = DataService(db, Policy(mode=Mode.FULL), models=MODELS)
    with pytest.raises(ValidationError, match="qty"):
        await off.change("wbo_checked", {"qty": 1}, {"qty": "many"})
    row = await db["wbo_checked"].find_one({})
    assert row is not None
    assert row["qty"] == 1


async def test_a_model_without_state_management_is_changed_with_save(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Plain(label="s", qty=3, note="keep").insert()
    RAN.clear()
    done = await service.change("wbo_plain", {"label": "s"}, {"label": "t"})
    assert (done.matched, done.affected, done.way) == (1, 1, Way.OBJECT)
    # the Save hooks run, never the SaveChanges ones
    assert RAN == ["save"]
    row = await db["wbo_plain"].find_one({"_id": doc.id})
    assert row is not None
    assert (row["label"], row["qty"], row["note"]) == ("t", 3, "keep")
    assert row["_revision_id"] != doc.beanie_state.revision_id
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False, "action": "change"}
        )
    ]
    assert entry["detail"]["way"] == "object"


async def test_a_model_without_state_management_validates_and_keeps_its_id(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Plain(label="s").insert()
    with pytest.raises(ValidationError, match="qty"):
        await service.change("wbo_plain", {"label": "s"}, {"qty": "many"})
    with pytest.raises(PolicyError, match="id"):
        await service.change("wbo_plain", {"label": "s"}, {"_id": "x"})
    row = await db["wbo_plain"].find_one({})
    assert row is not None
    assert (row["_id"], row["qty"]) == (doc.id, 0)


async def test_insert_and_delete_by_object_work_without_state_management(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await service.insert("wbo_plain", [{"label": "n"}])
    assert await db["wbo_plain"].count_documents({"label": "n"}) == 1
    gone = await service.delete("wbo_plain", {"label": "n"}, way=Way.OBJECT)
    assert gone.affected == 1
    assert await db["wbo_plain"].count_documents({}) == 0


async def test_a_stale_revision_is_refused_without_state_management(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Racing_(n=1).insert()
    with pytest.raises(RevisionChangedError) as refused:
        await service.change("wbo_racing_plain", {"n": 1}, {"n": 2})
    assert refused.value.beanie_hint
    row = await db["wbo_racing_plain"].find_one({"_id": doc.id})
    assert row is not None
    assert row["n"] == 99


async def test_a_change_without_state_management_keeps_unrelated_stored_keys(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await db["wbo_plain"].insert_one(
        {"label": "s", "qty": 0, "legacy": "kept by targeted update"}
    )
    done = await service.change("wbo_plain", {"label": "s"}, {"label": "t"})
    assert done.affected == 1
    row = await db["wbo_plain"].find_one({})
    assert row is not None
    assert row["label"] == "t"
    assert row["legacy"] == "kept by targeted update"


async def test_the_model_validates_as_its_own_settings_say(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Checked(qty=1).insert()
    with pytest.raises(ValidationError, match="qty") as refused:
        await service.change("wbo_checked", {"qty": 1}, {"qty": "heavy"})
    assert "heavy" not in describe_error(refused.value)
    row = await db["wbo_checked"].find_one({})
    assert row is not None
    assert row["qty"] == 1
    # the same text by query is written: a write by query does not validate
    done = await service.update(
        "wbo_checked", {"qty": 1}, {"$set": {"qty": "heavy"}}
    )
    assert done.affected == 1


async def test_a_stale_revision_is_refused_with_a_hint(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    audit = MemoryAudit()
    service = DataService(
        db,
        Policy(mode=Mode.FULL),
        journal=Journal(db),
        audit=audit,
        models=MODELS,
        run_hooks=set(MODELS),
    )
    doc = await Racing(n=1).insert()
    with pytest.raises(RevisionChangedError) as refused:
        await service.change("wbo_racing", {"n": 1}, {"n": 2})
    assert refused.value.beanie_hint
    assert refused.value.__cause__ is not None
    row = await db["wbo_racing"].find_one({"_id": doc.id})
    assert row is not None
    assert row["n"] == 99
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert entry["status"] == "failed"
    assert audit.events[-1].ok is False


async def test_a_row_deleted_between_the_load_and_the_save_asks_for_a_new_read(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Vanishing(n=1).insert()
    with pytest.raises(RevisionChangedError) as refused:
        await service.change("wbo_vanishing", {"n": 1}, {"n": 2})
    assert "was deleted or changed after it was read" in refused.value.message
    assert refused.value.beanie_hint == (
        "Read the document again and repeat the change."
    )
    assert refused.value.__cause__ is not None
    assert await db["wbo_vanishing"].find_one({"_id": doc.id}) is None


async def test_a_row_that_does_not_fit_the_model_is_refused_with_a_way_out(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    stored = await db["wbo_drifted"].insert_one({"n": "not-a-number"})
    with pytest.raises(AccessError) as refused:
        await service.change("wbo_drifted", {"n": "not-a-number"}, {"n": 2})
    assert "does not fit the model: n (int_parsing)" in refused.value.message
    assert "write by query" in str(refused.value.beanie_hint)
    assert refused.value.__cause__ is not None
    row = await db["wbo_drifted"].find_one({"_id": stored.inserted_id})
    assert row is not None
    assert row["n"] == "not-a-number"


async def test_the_error_of_a_hook_is_a_hook_error_with_its_cause(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Refusing(label="r").insert()
    with pytest.raises(HookError, match="ValueError") as refused:
        await service.change("wbo_refusing", {"label": "r"}, {"label": "q"})
    assert "stock is closed" not in str(refused.value)
    assert refused.value.beanie_hint
    assert isinstance(refused.value.__cause__, ValueError)
    row = await db["wbo_refusing"].find_one({})
    assert row is not None
    assert row["label"] == "r"


async def test_an_unexpected_error_of_a_validator_is_not_a_hook_error(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Breaking(label="ok").insert()
    with pytest.raises(AccessError, match="RuntimeError") as refused:
        await service.change(
            "wbo_breaking", {"label": "ok"}, {"label": "boom"}
        )
    assert not isinstance(refused.value, HookError)
    assert "secret-text" not in str(refused.value)
    assert isinstance(refused.value.__cause__, RuntimeError)


HOOK_KINDS = [
    ("wbo_hook_validation", "ValidationError"),
    ("wbo_hook_beanie", "UsageError"),
    ("wbo_hook_driver", "PyMongoError"),
]


@pytest.mark.parametrize("collection,kind", HOOK_KINDS)
@pytest.mark.parametrize(
    "operation", ["insert", "change", "delete", "restore"]
)
async def test_an_error_of_beanie_pydantic_or_the_driver_from_a_hook_is_a_hook_error(
    env: tuple[AsyncDatabase[Any], DataService],
    collection: str,
    kind: str,
    operation: str,
) -> None:
    db, service = env
    if operation == "insert":
        write = service.insert(collection, [{"label": "a"}])
    else:
        await db[collection].insert_one({"label": "a", "_deleted_at": None})
        if operation == "restore":
            await db[collection].update_many(
                {}, {"$set": {"_deleted_at": datetime.datetime.now()}}
            )
        write = {
            "change": lambda: service.change(
                collection, {"label": "a"}, {"label": "b"}
            ),
            "delete": lambda: service.delete(
                collection, {"label": "a"}, way=Way.OBJECT
            ),
            "restore": lambda: service.restore(
                collection, {"label": "a"}, way=Way.OBJECT
            ),
        }[operation]()
    with pytest.raises(HookError, match=kind) as refused:
        await write
    assert "secret-text" not in str(refused.value)
    assert "secret-text" not in describe_error(refused.value)
    assert refused.value.beanie_hint
    assert type(refused.value.__cause__).__name__ == kind


async def test_the_guards_are_the_ones_of_the_write_by_query(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    for index in range(3):
        await Ticket(title=f"t{index}", qty=7).insert()
    RAN.clear()
    with pytest.raises(PolicyError, match="matches 3") as refused:
        await service.change("wbo_ticket", {"qty": 7}, {"qty": 8})
    assert refused.value.beanie_hint
    with pytest.raises(ExpectedCountError):
        await service.change(
            "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, expected_count=2
        )
    plan = await service.change(
        "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, dry_run=True
    )
    assert (plan.matched, plan.affected, plan.dry_run) == (3, 0, True)
    assert len(plan.ids) == 3
    assert RAN == []
    assert await db["wbo_ticket"].count_documents({"qty": 7}) == 3
    done = await service.change(
        "wbo_ticket", {"qty": 7}, {"qty": 8}, many=True, expected_count=3
    )
    assert (done.matched, done.affected) == (3, 3)
    assert RAN == ["change"] * 3
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert entry["action"] == "change"
    assert sorted(entry["doc_ids"]) == sorted(done.ids)
    assert entry["detail"]["way"] == "object"


async def test_an_empty_filter_and_the_caps_are_refused_by_object_too(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Ticket(title="a").insert()
    with pytest.raises(PolicyError, match="empty filter"):
        await service.change("wbo_ticket", {}, {"qty": 1}, many=True)
    await db["wbo_ticket"].insert_many(
        [{"title": f"r{i}", "qty": 5} for i in range(101)]
    )
    with pytest.raises(PolicyError, match="100") as refused:
        await service.change("wbo_ticket", {"qty": 5}, {"qty": 6}, many=True)
    assert refused.value.beanie_hint
    assert await db["wbo_ticket"].count_documents({"qty": 6}) == 0


async def test_a_change_names_only_fields_the_model_declares(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="a").insert()
    RAN.clear()
    for values, word in (
        ({"colour": "red"}, "colour"),
        ({"revision_id": None}, "revision"),
        ({}, "nothing"),
    ):
        with pytest.raises(PolicyError, match=word) as refused:
            await service.change("wbo_ticket", {"title": "a"}, values)
        assert refused.value.beanie_hint
    assert RAN == []


async def test_the_id_of_a_document_cannot_be_changed_by_object(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="a").insert()
    with pytest.raises(PolicyError, match="id") as refused:
        await service.change("wbo_ticket", {"title": "a"}, {"_id": "other"})
    assert refused.value.beanie_hint


async def test_an_unbounded_policy_changes_by_object_past_the_cap(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await db["wbo_ticket"].insert_many(
        [{"title": f"u{i}", "qty": 4} for i in range(101)]
    )
    open_service = DataService(
        db,
        Policy(mode=Mode.FULL, allow_unbounded_write=True),
        models=service.models,
        run_hooks=set(MODELS),
    )
    done = await open_service.change(
        "wbo_ticket", {"qty": 4}, {"qty": 5}, many=True
    )
    assert (done.matched, done.affected) == (101, 101)


async def test_the_notes_of_each_way_say_what_ran(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="n").insert()
    plan = await service.change(
        "wbo_ticket", {"title": "n"}, {"qty": 1}, dry_run=True
    )
    assert plan.notes == ("a plan runs no hook and writes nothing",)
    query_plan = await service.update(
        "wbo_ticket", {"title": "n"}, {"$set": {"qty": 1}}, dry_run=True
    )
    assert query_plan.notes == ()
    gone = await service.delete("wbo_ticket", {"title": "n"}, way=Way.OBJECT)
    assert any("as objects" in note for note in gone.notes)
    back = await service.restore("wbo_ticket", {"title": "n"}, way=Way.OBJECT)
    assert any("as objects" in note for note in back.notes)
    by_query = await service.delete("wbo_ticket", {"title": "n"})
    assert any("did not run" in note for note in by_query.notes)
    assert by_query.way is Way.QUERY


async def test_a_value_the_model_does_not_accept_is_refused_and_not_written(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Loose(name="a").insert()
    with pytest.raises(ValidationError, match="name"):
        await service.change("wbo_loose", {"name": "a"}, {"name": 5})
    row = await db["wbo_loose"].find_one({"_id": doc.id})
    assert row is not None
    assert row["name"] == "a"
    (entry,) = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert entry["status"] == "failed"
    assert not entry["affected"]


async def test_the_text_of_a_hook_error_is_its_type_only(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, _ = env
    audit = MemoryAudit()
    service = DataService(
        db,
        Policy(mode=Mode.FULL),
        journal=Journal(db),
        audit=audit,
        models=MODELS,
        run_hooks=set(MODELS),
    )
    await Leaky(label="l").insert()
    with pytest.raises(HookError) as refused:
        await service.change("wbo_leaky", {"label": "l"}, {"label": "m"})
    text = str(refused.value)
    assert "ValueError" in text
    assert "hunter2" not in text
    assert isinstance(refused.value.__cause__, ValueError)
    assert "hunter2" in str(refused.value.__cause__)
    assert audit.events
    assert all("hunter2" not in str(e.error) for e in audit.events)
    rows = [
        r
        for name in (SERVICE, journal_collection(SERVICE))
        async for r in db[name].find({})
    ]
    assert "hunter2" not in str(rows)


@pytest.mark.parametrize(
    "name",
    ["save_changes", "shout", "__class__", "_x", "$set", "a.b", "model_dump"],
)
async def test_an_open_model_assigns_only_names_that_are_not_attributes(
    env: tuple[AsyncDatabase[Any], DataService], name: str
) -> None:
    db, service = env
    await Open(label="o").insert()
    RAN.clear()
    with pytest.raises(PolicyError) as refused:
        await service.change("wbo_open", {"label": "o"}, {name: 1})
    assert refused.value.beanie_hint
    assert RAN == []
    row = await db["wbo_open"].find_one({})
    assert row is not None
    assert name not in row


async def test_an_open_model_keeps_an_extra_field_it_does_not_declare(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Open(label="o").insert()
    done = await service.change("wbo_open", {"label": "o"}, {"note": "n"})
    assert (done.matched, done.affected) == (1, 1)
    row = await db["wbo_open"].find_one({})
    assert row is not None
    assert row["note"] == "n"


async def test_an_aliased_field_is_changed_by_its_stored_name(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Aliased().insert()
    done = await service.change("wbo_aliased", {"w": 0}, {"w": 3})
    assert done.affected == 1
    row = await db["wbo_aliased"].find_one({})
    assert row is not None
    assert row["w"] == 3


async def test_a_frozen_field_is_refused_and_is_not_a_hook_error(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    await Aliased().insert()
    with pytest.raises(ValidationError):
        await service.change("wbo_aliased", {"w": 0}, {"code": "y"})
    row = await db["wbo_aliased"].find_one({})
    assert row is not None
    assert row["code"] == "x"


async def test_a_field_the_model_does_not_dump_is_refused_when_a_write_was_expected(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Aliased().insert()
    done = await service.change("wbo_aliased", {"w": 0}, {"hidden": "z"})
    assert (done.matched, done.affected) == (1, 0)
    with pytest.raises(RevisionChangedError) as refused:
        await service.change(
            "wbo_aliased",
            {"w": 0},
            {"hidden": "z"},
            many=False,
            expected_count=1,
        )
    assert refused.value.beanie_hint


async def test_a_change_by_object_leaves_a_deleted_document_alone(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="d").insert()
    await service.delete("wbo_ticket", {"title": "d"})
    done = await service.change("wbo_ticket", {"title": "d"}, {"qty": 1})
    assert (done.matched, done.affected) == (0, 0)


async def test_a_delete_and_a_restore_by_object_journal_what_they_wrote(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    first = await Fragile(title="good").insert()
    await Fragile(title="bad").insert()
    with pytest.raises(HookError):
        await service.delete(
            "wbo_fragile",
            {"title": {"$in": ["good", "bad"]}},
            way=Way.OBJECT,
            many=True,
        )
    rows = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert rows[-1]["doc_ids"] == [first.id]
    assert rows[-1]["affected"] == 1
    await service.delete(
        "wbo_fragile", {"title": {"$in": ["good", "bad"]}}, many=True
    )
    with pytest.raises(HookError):
        await service.restore(
            "wbo_fragile",
            {"title": {"$in": ["good", "bad"]}},
            way=Way.OBJECT,
            many=True,
        )
    rows = [
        r
        async for r in db[journal_collection(SERVICE)].find(
            {"security": False}
        )
    ]
    assert rows[-1]["action"] == "restore"
    assert rows[-1]["doc_ids"] == [first.id]
    assert rows[-1]["affected"] == 1


async def test_the_objects_come_from_the_database_not_the_cache(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Cached(n=1).insert()
    assert len(await Cached.find({"n": 1}).to_list()) == 1
    await db["wbo_cached"].update_one({"_id": doc.id}, {"$set": {"n": 2}})
    done = await service.change("wbo_cached", {"n": 2}, {"n": 3})
    assert (done.matched, done.affected) == (1, 1)
    row = await db["wbo_cached"].find_one({})
    assert row is not None
    assert row["n"] == 3


def test_the_errors_of_a_write_by_object_are_not_access_refusals() -> None:
    assert issubclass(HookError, ExternalError)
    assert not issubclass(HookError, AccessError)
    assert issubclass(RevisionChangedError, StateError)
    assert not issubclass(RevisionChangedError, AccessError)
    assert issubclass(StoredValueError, StateError)


async def test_a_change_that_wrote_every_document_has_no_nothing_written_note(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="w").insert()
    done = await service.change("wbo_ticket", {"title": "w"}, {"qty": 9})
    assert (done.matched, done.affected) == (1, 1)
    assert not any("nothing was written" in note for note in done.notes)


async def test_a_change_that_writes_fewer_documents_than_expected_is_refused_with_a_hint(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="same", qty=5).insert()
    with pytest.raises(RevisionChangedError) as refused:
        await service.change(
            "wbo_ticket",
            {"title": "same"},
            {"qty": 5},
            many=False,
            expected_count=1,
        )
    assert refused.value.beanie_hint
    assert "0 of 1" in str(refused.value)


async def test_a_change_without_an_expected_count_that_writes_nothing_answers_zero(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="same", qty=5).insert()
    done = await service.change("wbo_ticket", {"title": "same"}, {"qty": 5})
    assert (done.matched, done.affected) == (1, 0)
    assert done.notes == (
        "the documents were written as objects: the hooks of the model ran "
        "and it validated as its own settings say",
    )


async def test_a_change_that_writes_all_expected_documents_is_not_refused(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    await Ticket(title="moved", qty=5).insert()
    done = await service.change(
        "wbo_ticket",
        {"title": "moved"},
        {"qty": 6},
        many=False,
        expected_count=1,
    )
    assert done.affected == 1
