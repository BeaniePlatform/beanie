"""Feature tests for container notebook rights profiles and logins in the embedded run."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import TokenLimit
from beanie.exceptions import AuthUnavailableError, NotebookError
from beanie.notebook._guard import Guard, RightsProfile
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.admin._notebook_rights import (
    login_name_for,
    rights_profile_for,
)
from beanie.platform.admin._panel_sessions import (
    PanelSessions,
    SessionSettings,
)
from tests.support.admin import open_embedded_client
from tests.support.database import init_on, unique_database_name
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


async def _seed_collections(db: AsyncDatabase[Any]) -> None:
    await db["pets"].insert_one({"name": "rex"})
    await db["orders"].insert_one({"total": 10})
    await init_on(db, Pet)


async def test_embedded_rights_profile_uses_host_principal_roles(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("pets"),),
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    who = Principal.of("ann", [reader], user_id="ann")
    async with open_embedded_client(
        scratch_db, person=who, models=[Pet]
    ) as client:
        response = await client.get("/")
        assert response.status_code == 200
        state = client.app.state.admin
        text = await rights_profile_for(state, RunMode.EMBEDDED)("ann")
        profile = RightsProfile.model_validate_json(text)
        guard = Guard(profile)
        guard.check("pets")
        guard.check_pipeline("pets", [{"$match": {}}])
        with pytest.raises(NotebookError, match="orders"):
            guard.check("orders")


async def test_embedded_rights_profile_respects_host_token_limit(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    wide = AccessRole(
        name="wide",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    limit = TokenLimit(
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Name("pets"),),
    )
    who = Principal.of("ann", [wide], limit=limit, user_id="ann")
    async with open_embedded_client(
        scratch_db, person=who, models=[Pet]
    ) as client:
        response = await client.get("/")
        assert response.status_code == 200
        state = client.app.state.admin
        text = await rights_profile_for(state, RunMode.EMBEDDED)("ann")
        profile = RightsProfile.model_validate_json(text)
        guard = Guard(profile)
        guard.check("pets")
        with pytest.raises(NotebookError, match="aggregate"):
            guard.check_pipeline("pets", [{"$match": {}}])
        with pytest.raises(NotebookError, match="orders"):
            guard.check("orders")


async def test_embedded_login_name_for_returns_host_role_notebook_login(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    who = Principal.of("ann", [reader], user_id="ann")
    async with open_embedded_client(
        scratch_db, person=who, models=[Pet]
    ) as client:
        response = await client.get("/")
        assert response.status_code == 200
        state = client.app.state.admin
        assert (
            await login_name_for(state, RunMode.EMBEDDED)("ann") == "analysts"
        )


async def test_embedded_login_name_for_refuses_conflicting_host_logins(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    first = AccessRole(
        name="nb-one",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    second = AccessRole(
        name="nb-two",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="ops",
    )
    who = Principal.of("ann", [first, second], user_id="ann")
    async with open_embedded_client(
        scratch_db, person=who, models=[Pet]
    ) as client:
        response = await client.get("/")
        assert response.status_code == 200
        state = client.app.state.admin
        with pytest.raises(NotebookError, match="different logins") as denied:
            await login_name_for(state, RunMode.EMBEDDED)("ann")
        assert denied.value.beanie_hint


async def test_embedded_unknown_person_fails_as_unknown_not_unsupported(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    async with open_embedded_client(scratch_db, models=[Pet]) as client:
        state = client.app.state.admin
        with pytest.raises(NotebookError) as caught:
            await rights_profile_for(state, RunMode.EMBEDDED)("nobody")
        assert "not known" in str(caught.value).lower()
        assert "not available in the embedded run yet" not in (
            caught.value.beanie_hint or ""
        )
        assert caught.value.beanie_hint


async def test_embedded_login_name_for_unknown_person_raises_notebook_error(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await _seed_collections(scratch_db)
    async with open_embedded_client(scratch_db, models=[Pet]) as client:
        state = client.app.state.admin
        with pytest.raises(NotebookError) as caught:
            await login_name_for(state, RunMode.EMBEDDED)("nobody")
        assert "not known" in str(caught.value).lower()
        assert caught.value.beanie_hint


async def test_notebook_principal_raises_auth_unavailable_when_store_is_down() -> (
    None
):
    db_name = unique_database_name("dead_nb_principal")
    dead: AsyncMongoClient[Any] = AsyncMongoClient(
        closed_dsn(db_name, timeout_ms=300)
    )
    try:
        sessions = PanelSessions(
            dead[db_name], "_beanie_admin", SessionSettings()
        )
        with pytest.raises(AuthUnavailableError) as caught:
            await sessions.notebook_principal("ann")
        assert caught.value.beanie_hint
    finally:
        await dead.close()
