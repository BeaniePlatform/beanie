"""Provider keys typed in the panel, shared by every process of a panel: two
apps on one database stand for two processes."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR, Secrets
from beanie.exceptions import AccessError
from beanie.platform.access import Principal, RunMode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._key_vault import MongoKeyVault
from beanie.platform.admin._keys import ProviderKeys
from beanie.platform.admin._sessions import admin_secrets
from tests.support.admin import (
    EMBEDDED_TOKEN,
    SessionClient,
    open_embedded_client,
)
from tests.support.commands import CommandLog
from tests.support.database import scratch_database
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

KEY = "sk-ant-api-0123456789abcdef"
OLD = "o" * 40
NEW = "n" * 40
SERVICE = "_beanie_admin"
ANN = ("ann", "session-1")
KEYS = f"{SERVICE}_provider_keys"


def person(name: str = "ann", session: str = "site-session-1") -> Principal:
    return Principal(name=name, user_id=name, roles=(ADMINISTRATOR,), session=session)


def config(secret: str | Secrets = OLD) -> AdminConfig:
    return AdminConfig(
        run=RunMode.EMBEDDED,
        secret=secret,
        secure_cookies=False,
        assistant=True,
    )


async def add(client: SessionClient, provider: str, key: str = KEY) -> None:
    reply = await client.post(
        "/keys/add",
        data={"provider": provider, "key": key},
        headers=EMBEDDED_TOKEN,
    )
    assert reply.status_code == 303, reply.text


async def rows_of(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [row async for row in db[KEYS].find({})]


@pytest.fixture(autouse=True)
def environment(monkeypatch: Any) -> None:
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


async def test_a_key_typed_on_one_process_is_used_by_another(
    make_embedded_client: Callable[..., Any],
) -> None:
    first = await make_embedded_client(config=config(), person=person())
    second = await make_embedded_client(config=config(), person=person())
    await add(first, "openai")
    page = (await second.get("/keys")).text
    assert "...cdef" in page


async def test_another_person_or_session_does_not_see_the_key(
    make_embedded_client: Callable[..., Any],
) -> None:
    ann = await make_embedded_client(config=config(), person=person())
    await add(ann, "openai")
    bob = await make_embedded_client(
        config=config(), person=person("bob", "site-session-2")
    )
    again = await make_embedded_client(
        config=config(), person=person("ann", "site-session-9")
    )
    assert "...cdef" not in (await bob.get("/keys")).text
    assert "...cdef" not in (await again.get("/keys")).text


async def test_the_database_holds_the_key_sealed_and_nowhere_in_the_clear(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    stored = [
        d
        for name in await scratch_db.list_collection_names()
        async for d in scratch_db[name].find({})
    ]
    assert KEY not in json.dumps(stored, default=repr)
    (row,) = await rows_of(scratch_db)
    assert set(row["keys"]) == {"openai"}
    assert isinstance(row["keys"]["openai"], bytes)
    assert KEY.encode() not in row["keys"]["openai"]
    assert "ann" not in json.dumps(row, default=repr)


async def test_the_keys_of_a_person_expire_on_their_own(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    indexes = await scratch_db[KEYS].index_information()
    expiry = [i for i in indexes.values() if i["key"] == [("expires", 1)]]
    assert any(
        i.get("expireAfterSeconds") == 0 and "partialFilterExpression" not in i
        for i in expiry
    )
    (row,) = await rows_of(scratch_db)
    left = row["expires"].replace(tzinfo=dt.UTC) - dt.datetime.now(dt.UTC)
    assert dt.timedelta(minutes=59) < left <= dt.timedelta(hours=1)


async def test_using_a_key_keeps_it_for_another_hour(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    soon = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)
    await scratch_db[KEYS].update_many({}, {"$set": {"expires": soon}})
    assert "...cdef" in (await client.get("/keys")).text
    (row,) = await rows_of(scratch_db)
    left = row["expires"].replace(tzinfo=dt.UTC) - dt.datetime.now(dt.UTC)
    assert left > dt.timedelta(minutes=59)


async def test_a_key_past_its_time_is_gone_before_the_database_sweeps_it(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    past = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=5)
    await scratch_db[KEYS].update_many({}, {"$set": {"expires": past}})
    assert "...cdef" not in (await client.get("/keys")).text


async def test_deleting_the_key_removes_it_from_the_database(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    await add(client, "mistral")
    await client.post(
        "/keys/delete", data={"provider": "openai"}, headers=EMBEDDED_TOKEN
    )
    (row,) = await rows_of(scratch_db)
    assert set(row["keys"]) == {"mistral"}
    await client.post(
        "/keys/delete", data={"provider": "mistral"}, headers=EMBEDDED_TOKEN
    )
    assert await rows_of(scratch_db) == []


async def test_a_sealed_key_moved_to_another_person_does_not_open(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    ann = await make_embedded_client(config=config(), person=person())
    bob = await make_embedded_client(
        config=config(), person=person("bob", "site-session-2")
    )
    await add(ann, "openai")
    await add(bob, "anthropic", "sk-bobs-0123456789abcdef-wxyz")
    anns = next(r for r in await rows_of(scratch_db) if "openai" in r["keys"])
    bobs = next(
        r for r in await rows_of(scratch_db) if "anthropic" in r["keys"]
    )
    await scratch_db[KEYS].update_one(
        {"_id": bobs["_id"]}, {"$set": {"keys.openai": anns["keys"]["openai"]}}
    )
    page = (await bob.get("/keys")).text
    assert "...cdef" not in page
    assert "Type it again" in page
    assert (
        await bob.app.state.admin.keys.resolve(
            ("bob", "site-session-2"), "openai"
        )
        is None
    )


def keys_on(
    db: AsyncDatabase[Any], secret: str | Secrets, **options: Any
) -> ProviderKeys:
    """What a process of a panel with this secret holds, on one database."""

    async def database() -> AsyncDatabase[Any]:
        await db.command("ping")  # as the panel does before it opens
        return db

    return ProviderKeys(
        MongoKeyVault(database, SERVICE, admin_secrets(secret), **options),
        env={},
    )


async def test_a_key_sealed_before_the_secret_changed_still_opens(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await keys_on(scratch_db, OLD).save(ANN, "openai", KEY)
    (before,) = await rows_of(scratch_db)
    rotated = keys_on(scratch_db, Secrets(current=NEW, previous=(OLD,)))
    found = await rotated.resolve(ANN, "openai")
    assert found is not None
    assert found.reveal() == KEY
    (after,) = await rows_of(scratch_db)
    assert after["keys"]["openai"] != before["keys"]["openai"]
    # sealed again with the new secret: it alone opens it now
    found = await keys_on(scratch_db, NEW).resolve(ANN, "openai")
    assert found is not None
    assert found.reveal() == KEY
    # a key that the current secret opens is left as it is
    (again,) = await rows_of(scratch_db)
    assert again["keys"]["openai"] == after["keys"]["openai"]


async def test_a_key_of_a_secret_that_is_gone_asks_to_type_it_again(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await keys_on(scratch_db, OLD).save(ANN, "openai", KEY)
    new = keys_on(scratch_db, NEW)
    assert await new.resolve(ANN, "openai") is None
    (shown,) = [r for r in await new.rows(ANN) if r.provider == "openai"]
    assert shown.unreadable
    assert shown.session_masked is None
    assert KEY not in repr(shown)
    await new.save(ANN, "openai", "sk-typed-again-0123456789abcd")
    found = await new.resolve(ANN, "openai")
    assert found is not None
    assert found.reveal() == "sk-typed-again-0123456789abcd"
    (shown,) = [r for r in await new.rows(ANN) if r.provider == "openai"]
    assert not shown.unreadable


async def test_the_page_says_a_key_that_cannot_be_opened_is_to_be_typed_again(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    (row,) = await rows_of(scratch_db)
    sealed = bytearray(row["keys"]["openai"])
    sealed[-1] ^= 1  # as if another secret had sealed it
    await scratch_db[KEYS].update_one(
        {"_id": row["_id"]}, {"$set": {"keys.openai": bytes(sealed)}}
    )
    page = (await client.get("/keys")).text
    assert "...cdef" not in page
    assert "Type it again" in page
    assert KEY not in page


async def test_a_key_from_the_environment_is_never_stored(
    make_embedded_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env-0123456789ab")
    client = await make_embedded_client(config=config(), person=person())
    page = (await client.get("/keys")).text
    assert "ANTHROPIC_API_KEY" in page
    found = await client.app.state.admin.keys.resolve(
        ("ann", "site-session-1"), "anthropic"
    )
    assert found is not None
    assert found.reveal() == "sk-from-env-0123456789ab"
    assert await rows_of(scratch_db) == []


async def test_a_session_keeps_a_bounded_number_of_provider_keys(
    make_embedded_client: Callable[..., Any],
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    for number in range(20):
        await add(client, f"provider-{number}")
    refused = await client.post(
        "/keys/add",
        data={"provider": "one-more", "key": KEY},
        headers=EMBEDDED_TOKEN,
    )
    assert refused.status_code == 400
    assert "at most 20" in refused.text
    assert "Delete a key you do not use" in refused.text
    await add(client, "provider-3", "sk-replaced-0123456789wxyz")


async def test_a_key_typed_again_after_it_ran_out_does_not_bring_back_old_ones(
    make_embedded_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    past = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=5)
    await scratch_db[KEYS].update_many({}, {"$set": {"expires": past}})
    await add(client, "mistral", "sk-second-0123456789abcdef")
    (row,) = await rows_of(scratch_db)
    assert set(row["keys"]) == {"mistral"}


async def test_without_a_database_the_keys_say_so_with_a_hint() -> None:
    state = AdminState(
        config(),
        uri=closed_dsn("unreachable_keys", timeout_ms=200),
        database_name="unreachable_keys",
    )
    state.config = config().model_copy(update={"connect_timeout_ms": 200})
    try:
        with pytest.raises(AccessError) as refused:
            await state.service_database()
    finally:
        await state.close()
    assert refused.value.beanie_hint is not None


@pytest.mark.parametrize("junk", ["not bytes", 12, None, {"a": 1}])
async def test_a_stored_value_that_is_not_a_sealed_key_is_unreadable(
    make_embedded_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    junk: Any,
) -> None:
    client = await make_embedded_client(config=config(), person=person())
    await add(client, "openai")
    (row,) = await rows_of(scratch_db)
    await scratch_db[KEYS].update_one(
        {"_id": row["_id"]}, {"$set": {"keys.openai": junk}}
    )
    reply = await client.get("/keys")
    assert reply.status_code == 200
    assert "Type it again" in reply.text
    assert "...cdef" not in reply.text


async def test_the_assistant_panel_reads_the_keys_of_a_person_once() -> None:
    pytest.importorskip("pydantic_ai")
    log = CommandLog()
    async with (
        scratch_database("admin", listeners=[log]) as db,
        open_embedded_client(
            db,
            config=AdminConfig(
                run=RunMode.EMBEDDED,
                secret=OLD,
                secure_cookies=False,
                assistant=True,
            ),
            person=person(),
        ) as client,
    ):
        await add(client, "openai")
        log.clear()
        assert (await client.get("/assistant/panel")).status_code == 200
        reads = [c for c in log.commands if c.get("find") == KEYS]
        assert len(reads) == 1
