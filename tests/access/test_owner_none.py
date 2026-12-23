"""BEANI-2348 S7 (decision 1044 C): `owner: str | None = None` represents the
local machine owner (`None`) vs any authenticated user (`str`), deleting the
`"local"` magic string sentinel so a real user named `"local"` never collides
with local mode and is not forbidden as a username.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from starlette.requests import Request

from beanie._odm.privileges import Privileges
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import NotebookError
from beanie.platform.access import Mode, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._common import who, who_of
from beanie.platform.admin._key_vault import MemoryKeyVault
from beanie.platform.admin._keys import ProviderKeys
from beanie.platform.admin._notebook_rights import (
    login_name_for,
    rights_profile_for,
)
from beanie.platform.admin._notebook_setup import notebook_right_check
from beanie.platform.admin._notebook_store import CollectionStore, FileStore
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.admin._shell import keeper_of, viewer_of
from beanie.platform.explore import _store as store_mod
from beanie.platform.explore._store import ALL_COLLECTIONS, QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


def _request(principal: Principal | None = None) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
    }
    if principal is not None:
        scope[SCOPE_PRINCIPAL] = principal
    return Request(scope)


def _sample_ipynb(title: str) -> dict[str, Any]:
    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"beanie": {"title": title}},
        "cells": [],
    }


# -------------------------------------------------------------- sentinel gone


def test_local_owner_magic_string_sentinel_is_deleted() -> None:
    assert not hasattr(store_mod, "LOCAL_OWNER")


def test_principal_owner_has_user_id_none_and_never_collides_with_local_user() -> (
    None
):
    local_owner = Principal.owner()
    real_local_user = Principal.of("local", [ADMINISTRATOR], user_id="local")
    assert local_owner.local is True
    assert local_owner.user_id is None
    assert real_local_user.local is False
    assert real_local_user.user_id == "local"
    assert local_owner != real_local_user


# -------------------------------------------------------------- admin helpers


async def test_who_of_and_provider_keys_separate_local_mode_from_user_named_local() -> (
    None
):
    local_req = _request(Principal.owner())
    bare_req = _request(None)
    user_req = _request(
        Principal.of("local", [ADMINISTRATOR], session="sess-1")
    )

    assert who_of(local_req) == (None, "")
    assert who_of(bare_req) == (None, "")
    assert who_of(user_req) == ("local", "sess-1")

    keys = ProviderKeys(MemoryKeyVault(), env={})
    await keys.save((None, ""), "openai", "sk-local-owner-key-123456")
    await keys.save(("local", ""), "openai", "sk-user-named-local-987654")
    local_secret = await keys.resolve((None, ""), "openai")
    user_secret = await keys.resolve(("local", ""), "openai")
    assert local_secret is not None
    assert user_secret is not None
    assert local_secret.reveal() == "sk-local-owner-key-123456"
    assert user_secret.reveal() == "sk-user-named-local-987654"
    await keys.end_session((None, ""))
    assert await keys.resolve((None, ""), "openai") is None
    still_user = await keys.resolve(("local", ""), "openai")
    assert still_user is not None
    assert still_user.reveal() == "sk-user-named-local-987654"


def test_viewer_of_and_keeper_of_return_none_for_local_and_str_for_local_user() -> (
    None
):
    local_req = _request(Principal.owner())
    bare_req = _request(None)
    user_with_id = _request(
        Principal.of("local", [ADMINISTRATOR], user_id="uid-local")
    )
    user_without_id = _request(Principal.of("local", [ADMINISTRATOR]))

    assert viewer_of(local_req)["user"] is None
    assert keeper_of(local_req, set())["user"] is None
    assert viewer_of(bare_req)["user"] is None
    assert keeper_of(bare_req, set())["user"] is None
    assert viewer_of(user_with_id)["user"] == "uid-local"
    assert viewer_of(user_without_id)["user"] == "local"


def test_notebook_owner_of_returns_none_for_local_and_str_for_local_user() -> (
    None
):
    assert who(_request(Principal.owner())) is None
    assert who(_request(None)) is None
    assert who(_request(Principal.of("local", [ADMINISTRATOR]))) == "local"


# -------------------------------------------------------------- notebook stores


async def test_notebook_stores_separate_none_owner_from_user_named_local(
    tmp_path: Path,
) -> None:
    file_store = FileStore(tmp_path)
    saved_local = await file_store.save(
        None,
        "nb1",
        "Local Owner Book",
        _sample_ipynb("Local Owner Book"),
        revision=None,
    )
    saved_user = await file_store.save(
        "local",
        "nb1",
        "User Local Book",
        _sample_ipynb("User Local Book"),
        revision=None,
    )
    assert saved_local.owner is None
    assert saved_user.owner == "local"

    local_list = await file_store.list_of(None)
    user_list = await file_store.list_of("local")
    assert [s.title for s in local_list] == ["Local Owner Book"]
    assert [s.title for s in user_list] == ["User Local Book"]

    loaded_local = await file_store.load(None, "nb1")
    loaded_user = await file_store.load("local", "nb1")
    assert loaded_local is not None
    assert loaded_local.owner is None
    assert loaded_local.title == "Local Owner Book"
    assert loaded_user is not None
    assert loaded_user.owner == "local"
    assert loaded_user.title == "User Local Book"

    assert await file_store.delete(None, "nb1") is True
    assert await file_store.load(None, "nb1") is None
    assert await file_store.load("local", "nb1") is not None

    async with scratch_database("acc_nb_owner") as db:
        col_store = CollectionStore(db["_beanie_admin_notebooks"])
        col_local = await col_store.save(
            None,
            "nb-local",
            "Local Owner Book",
            _sample_ipynb("Local Owner Book"),
            revision=None,
        )
        col_user = await col_store.save(
            "local",
            "nb-user",
            "User Local Book",
            _sample_ipynb("User Local Book"),
            revision=None,
        )
        assert col_local.owner is None
        assert col_user.owner == "local"
        assert [s.title for s in await col_store.list_of(None)] == [
            "Local Owner Book"
        ]
        assert [s.title for s in await col_store.list_of("local")] == [
            "User Local Book"
        ]
        assert await col_store.load(None, "nb-user") is None
        assert await col_store.load("local", "nb-local") is None
        assert await col_store.delete(None, "nb-user") is False
        assert await col_store.delete(None, "nb-local") is True
        assert await col_store.load(None, "nb-local") is None
        assert await col_store.load("local", "nb-user") is not None


# -------------------------------------------------------------- saved queries


async def test_real_user_named_local_allowed_and_orphaned_without_colliding_with_none() -> (
    None
):
    async with scratch_database("acc_sq_local") as db:
        accounts = Accounts(db)
        await accounts._start()
        # A real user named "local" is allowed (zero reserved usernames).
        await accounts.create_user("local", [ADMINISTRATOR.name])
        directory = await accounts.directory()
        local_uid = next(
            uid for uid, name in directory.items() if name == "local"
        )

        backing = ServiceBacking(db, directory=accounts.directory)
        store = QueryStore(backing=backing)
        query = {
            "collection": "orders",
            "pipeline": [{"$match": {"ok": True}}],
        }

        await store.asave(
            "daily", query, user=None, owner_name=None, on=ALL_COLLECTIONS
        )
        await store.asave(
            "daily",
            query,
            user=local_uid,
            owner_name="local",
            on=ALL_COLLECTIONS,
        )

        loaded = await ServiceBacking(db, directory=accounts.directory).load()
        by_owner = {
            row["owner"]: (row["owner_name"], row["orphan"]) for row in loaded
        }
        assert by_owner == {
            None: (None, False),
            local_uid: ("local", False),
        }

        reloaded = QueryStore(
            backing=ServiceBacking(db, directory=accounts.directory)
        )
        await reloaded.refresh(max_age=0)
        assert reloaded.get("daily", user=None, on=ALL_COLLECTIONS) == query
        assert (
            reloaded.get("daily", user=local_uid, on=ALL_COLLECTIONS) == query
        )

        # Deleting the real user named "local" marks only their query as orphan,
        # leaving the local-machine (owner=None) query untouched.
        await accounts.delete_user("local")
        after_delete = await ServiceBacking(
            db, directory=accounts.directory
        ).load()
        by_owner_after = {
            row["owner"]: (row["owner_name"], row["orphan"])
            for row in after_delete
        }
        assert by_owner_after == {
            None: (None, False),
            local_uid: ("local", True),
        }

        # Even a stored query with literal owner_id="local" is treated as a
        # real (deleted) user orphan when not in the directory — no magic string!
        shown_literal = ServiceBacking._shown("local", "local", directory)
        assert shown_literal["orphan"] is True
        shown_none = ServiceBacking._shown(None, None, directory)
        assert shown_none["orphan"] is False


# -------------------------------------------------------------- MCP runtime


async def test_mcp_local_mode_uses_none_for_journal_user_and_toolbox_owner() -> (
    None
):
    async with scratch_database("mcp_own_none") as db:
        session = Session(
            db,
            Privileges(),
            cast(Any, MemoryAudit()),
            QueryStore(),
            McpConfig(
                run=RunMode.LOCAL,
                mode=Mode.READ_ONLY,
                history=True,
            ),
        )
        assert session.local_toolbox().owner is None
        assert session.journal is not None
        await session.journal.begin(
            action="update", collection="orders", doc_ids=[1], detail={}
        )
        [row] = await session.journal.entries("orders", 1)
        assert row.user is None


# -------------------------------------------------------------- shared-mode fail-closed guards


async def test_shared_mode_notebook_right_and_profile_fail_closed_for_owner_none() -> (
    None
):
    state = AdminState(AdminConfig())
    server_allowed = notebook_right_check(state, RunMode.SERVER)
    local_allowed = notebook_right_check(state, RunMode.LOCAL)
    assert await server_allowed(None) is False
    assert await local_allowed(None) is True

    produce_rights = rights_profile_for(state, RunMode.SERVER)
    with pytest.raises(NotebookError, match="not known") as rights_err:
        await produce_rights(None)
    assert rights_err.value.beanie_hint is not None

    produce_login = login_name_for(state, RunMode.EMBEDDED)
    with pytest.raises(NotebookError, match="not known") as login_err:
        await produce_login(None)
    assert login_err.value.beanie_hint is not None
