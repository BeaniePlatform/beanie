"""The sessions of the panel, the provider keys and the container notebook
sessions are Beanie Documents: each store has a collection of its own named
after the service collection, no `kind` field, and the service collection
itself is never made. A row that is not of the format is skipped and named in
the log."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.exceptions import AccessError
from beanie.platform.admin._key_vault import MongoKeyVault, ProviderKeyData
from beanie.platform.admin._notebook_sessions import (
    ContainerSessionData,
    ContainerSessionStore,
)
from beanie.platform.admin._panel_sessions import (
    PanelNotebookData,
    PanelSessionData,
    PanelSessions,
    SessionSettings,
)
from beanie.platform.admin._sessions import admin_secrets
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

SERVICE = "_shop"
SECRET = "s" * 40
NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("panel_docs") as database:
        yield database


def _vault(db: AsyncDatabase[Any]) -> MongoKeyVault:
    async def database() -> AsyncDatabase[Any]:
        await asyncio.sleep(0)
        return db

    return MongoKeyVault(database, SERVICE, admin_secrets(SECRET))


async def test_a_session_lands_in_its_own_collection_without_a_kind(
    scratch_db: AsyncDatabase[Any],
) -> None:
    sessions = PanelSessions(scratch_db, SERVICE, SessionSettings())
    await sessions.start("ann", "r" * 64)
    assert await scratch_db.list_collection_names() == [
        f"{SERVICE}_panel_sessions"
    ]
    [row] = await scratch_db[f"{SERVICE}_panel_sessions"].find({}).to_list()
    assert "kind" not in row
    assert row["person"] == "ann"
    index = (
        await scratch_db[f"{SERVICE}_panel_sessions"].index_information()
    )["panel_session_expiry"]
    assert index["key"] == [("expires", 1)]
    assert index["expireAfterSeconds"] == 0
    assert "partialFilterExpression" not in index


async def test_the_notebook_right_of_a_person_has_a_collection_of_its_own(
    scratch_db: AsyncDatabase[Any],
) -> None:
    sessions = PanelSessions(scratch_db, SERVICE, SessionSettings())
    await sessions.note_notebook("ann", True)
    assert await sessions.notebook_held("ann") is True
    assert await scratch_db.list_collection_names() == [
        f"{SERVICE}_panel_notebook_rights"
    ]
    [row] = (
        await scratch_db[f"{SERVICE}_panel_notebook_rights"].find({}).to_list()
    )
    assert "kind" not in row
    assert row["person"] == "ann"


async def test_a_damaged_session_row_is_no_session_and_is_named(
    scratch_db: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    sessions = PanelSessions(scratch_db, SERVICE, SessionSettings())
    started = await sessions.start("ann", "r" * 64)
    rows = scratch_db[f"{SERVICE}_panel_sessions"]
    [row] = await rows.find({}).to_list()
    await rows.update_one({"_id": row["_id"]}, {"$unset": {"csrf": ""}})
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        assert await sessions.find(started.sid, "ann", "r" * 64) is None
    assert str(row["_id"]) in caplog.text


def test_a_session_row_is_frozen_and_has_limits() -> None:
    row = PanelSessionData(
        sid_hash="h",
        person="ann",
        rights="r" * 64,
        csrf="c",
        created=NOW,
        last_seen=NOW,
        expires=NOW,
    )
    with pytest.raises(ValidationError):
        row.person = "bob"
    with pytest.raises(ValidationError):
        PanelSessionData(
            sid_hash="h",
            person="ann",
            rights="r" * 65,
            csrf="c",
            created=NOW,
            last_seen=NOW,
            expires=NOW,
        )


async def test_a_key_lands_in_its_own_collection_without_a_kind(
    scratch_db: AsyncDatabase[Any],
) -> None:
    vault = _vault(scratch_db)
    await vault.put(("ann", "s1"), "openai", "sk-0123456789abcdef")
    assert await scratch_db.list_collection_names() == [
        f"{SERVICE}_provider_keys"
    ]
    [row] = await scratch_db[f"{SERVICE}_provider_keys"].find({}).to_list()
    assert "kind" not in row
    index = (await scratch_db[f"{SERVICE}_provider_keys"].index_information())[
        "provider_keys_expiry"
    ]
    assert index["expireAfterSeconds"] == 0
    assert "partialFilterExpression" not in index
    held = await vault.load(("ann", "s1"))
    assert held.keys["openai"].reveal() == "sk-0123456789abcdef"


async def test_a_damaged_key_row_is_no_keys_and_is_named(
    scratch_db: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    vault = _vault(scratch_db)
    await vault.put(("ann", "s1"), "openai", "sk-0123456789abcdef")
    rows = scratch_db[f"{SERVICE}_provider_keys"]
    [row] = await rows.find({}).to_list()
    await rows.update_one({"_id": row["_id"]}, {"$set": {"stray": 1}})
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        held = await vault.load(("ann", "s1"))
    assert held.keys == {}
    assert str(row["_id"]) in caplog.text


def test_a_key_row_is_frozen_and_has_limits() -> None:
    row = ProviderKeyData(holder="h", keys={"openai": b"x"}, expires=NOW)
    with pytest.raises(ValidationError):
        row.keys = {}
    with pytest.raises(ValidationError):
        ProviderKeyData(
            holder="h", keys={f"p{n}": b"x" for n in range(21)}, expires=NOW
        )


async def test_a_container_session_lands_in_its_own_collection(
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = ContainerSessionStore(lambda: scratch_db, SERVICE)
    await store.claim("sid-1", "ann", "nb", runner="r")
    assert await scratch_db.list_collection_names() == [
        f"{SERVICE}_container_sessions"
    ]
    [row] = (
        await scratch_db[f"{SERVICE}_container_sessions"].find({}).to_list()
    )
    assert "kind" not in row
    found = await store.find_active("ann", "nb")
    assert found is not None
    assert found.session_id == "sid-1"
    indexes = await scratch_db[
        f"{SERVICE}_container_sessions"
    ].index_information()
    assert indexes["container_notebook_expiry"]["expireAfterSeconds"] == 0
    assert indexes["container_notebook_active"]["unique"] is True


async def test_a_session_in_use_moves_its_expiry_once_a_minute(
    scratch_db: AsyncDatabase[Any],
) -> None:
    clock = [NOW]
    sessions = PanelSessions(
        scratch_db, SERVICE, SessionSettings(), clock=lambda: clock[0]
    )
    started = await sessions.start("ann", "r" * 64)
    rows = scratch_db[f"{SERVICE}_panel_sessions"]
    [first] = await rows.find({}).to_list()
    clock[0] = NOW + dt.timedelta(seconds=30)
    assert await sessions.find(started.sid, "ann", "r" * 64) is not None
    [same] = await rows.find({}).to_list()
    assert same["last_seen"] == first["last_seen"]
    clock[0] = NOW + dt.timedelta(minutes=2)
    found = await sessions.find(started.sid, "ann", "r" * 64)
    assert found is not None
    assert found.last_seen == clock[0]
    [moved] = await rows.find({}).to_list()
    assert moved["last_seen"].replace(tzinfo=dt.UTC) == clock[0]
    assert moved["expires"] > first["expires"]


@pytest.mark.parametrize(
    "suffix, field",
    [
        ("panel_sessions", "sid_hash"),
        ("panel_notebook_rights", "person"),
        ("provider_keys", "holder"),
        ("container_sessions", "session_id"),
    ],
)
async def test_a_store_has_one_row_for_each_of_its_keys(
    scratch_db: AsyncDatabase[Any], suffix: str, field: str
) -> None:
    await PanelSessions(scratch_db, SERVICE, SessionSettings()).start(
        "ann", "r" * 64
    )
    await PanelSessions(scratch_db, SERVICE, SessionSettings()).note_notebook(
        "ann", True
    )
    await _vault(scratch_db).put(
        ("ann", "s1"), "openai", "sk-0123456789abcdef"
    )
    await ContainerSessionStore(lambda: scratch_db, SERVICE).claim(
        "sid-1", "ann", "nb"
    )
    rows = scratch_db[f"{SERVICE}_{suffix}"]
    [row] = await rows.find({}).to_list()
    del row["_id"]
    if "owner" in row:  # the other unique index of the container sessions
        row["owner"] = "bob"
    with pytest.raises(DuplicateKeyError):
        await rows.insert_one(row)
    assert field in row


def test_a_note_is_frozen() -> None:
    note = PanelNotebookData(
        person="ann",
        notebook=True,
        roles=[],
        limit=None,
        seen=NOW,
        expires=NOW,
    )
    with pytest.raises(ValidationError):
        note.notebook = False


def test_a_container_session_row_is_frozen() -> None:
    row = ContainerSessionData(
        session_id="s",
        owner=None,
        notebook="nb",
        active=True,
        updated=NOW,
        expires=NOW,
    )
    with pytest.raises(ValidationError):
        row.active = False


async def test_a_note_is_written_again_when_what_it_says_changes_or_ages(
    scratch_db: AsyncDatabase[Any],
) -> None:
    clock = [NOW]
    sessions = PanelSessions(
        scratch_db, SERVICE, SessionSettings(), clock=lambda: clock[0]
    )
    notes = scratch_db[f"{SERVICE}_panel_notebook_rights"]
    limit = TokenLimit(mode=Mode.READ_ONLY, rights=frozenset({Right.READ}))

    async def seen() -> dt.datetime:
        [row] = await notes.find({}).to_list()
        return row["seen"].replace(tzinfo=dt.UTC)

    await sessions.note_notebook("ann", True)
    assert await seen() == NOW
    clock[0] = NOW + dt.timedelta(seconds=59)
    await sessions.note_notebook("ann", True)
    assert await seen() == NOW
    for held, roles, limited in [
        (False, (), None),
        (False, (ADMINISTRATOR,), None),
        (False, (ADMINISTRATOR,), limit),
    ]:
        clock[0] += dt.timedelta(seconds=1)
        await sessions.note_notebook("ann", held, roles=roles, limit=limited)
        assert await seen() == clock[0]
    clock[0] += dt.timedelta(seconds=60)
    await sessions.note_notebook(
        "ann", False, roles=(ADMINISTRATOR,), limit=limit
    )
    assert await seen() == clock[0]
    await notes.update_one({}, {"$set": {"expires": clock[0]}})
    clock[0] += dt.timedelta(seconds=0)
    await sessions.note_notebook(
        "ann", False, roles=(ADMINISTRATOR,), limit=limit
    )
    [row] = await notes.find({}).to_list()
    assert row["expires"].replace(tzinfo=dt.UTC) > clock[0]


async def test_a_key_in_use_moves_its_expiry_once_a_minute(
    scratch_db: AsyncDatabase[Any],
) -> None:
    clock = [NOW]

    async def database() -> AsyncDatabase[Any]:
        await asyncio.sleep(0)
        return scratch_db

    vault = MongoKeyVault(
        database, SERVICE, admin_secrets(SECRET), clock=lambda: clock[0]
    )
    await vault.put(("ann", "s1"), "openai", "sk-0123456789abcdef")
    rows = scratch_db[f"{SERVICE}_provider_keys"]

    async def expires() -> dt.datetime:
        [row] = await rows.find({}).to_list()
        return row["expires"].replace(tzinfo=dt.UTC)

    first = await expires()
    clock[0] = NOW + dt.timedelta(seconds=60)
    await vault.load(("ann", "s1"))
    assert await expires() == first
    clock[0] = NOW + dt.timedelta(seconds=61)
    await vault.load(("ann", "s1"))
    assert await expires() == clock[0] + dt.timedelta(hours=1)


@pytest.mark.parametrize(
    "what, collection",
    [
        ("sessions", "_shop_panel_sessions"),
        ("rights", "_shop_panel_notebook_rights"),
        ("keys", "_shop_provider_keys"),
        ("containers", "_shop_container_sessions"),
    ],
)
async def test_a_database_user_who_may_not_make_the_index_is_told_how(
    what: str, collection: str
) -> None:
    name = unique_database_name("panel_index")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]

        async def database() -> AsyncDatabase[Any]:
            await asyncio.sleep(0)
            return db

        panel = PanelSessions(db, "_shop", SessionSettings())
        vault = MongoKeyVault(database, "_shop", admin_secrets(SECRET))
        containers = ContainerSessionStore(lambda: db, "_shop")
        uses = {
            "sessions": lambda: panel.start("ann", "r" * 64),
            "rights": lambda: panel.note_notebook("ann", True),
            "keys": lambda: vault.put(
                ("ann", "s1"), "openai", "sk-0123456789abcdef"
            ),
            "containers": lambda: containers.claim("sid-1", "ann", "nb"),
        }
        try:
            async with failpoint(
                client,
                data={"failCommands": ["createIndexes"], "errorCode": 13},
            ):
                with pytest.raises(AccessError) as refused:
                    await uses[what]()
            assert "could not make its index" in refused.value.args[0]
            assert collection in str(refused.value.beanie_hint)
            assert isinstance(refused.value.__cause__, PyMongoError)
        finally:
            await client.drop_database(name)
