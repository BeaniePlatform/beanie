"""Feature tests for embedded admin panel sessions, cookies, CSRF binding, and notebook right storage."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import os
import subprocess
import sys
import textwrap
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from http.cookies import SimpleCookie
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import (
    AdminConfig,
    SessionSettings,
    create_admin_app,
    end_panel_session,
)
from beanie.platform.admin._app import notebook_right_check
from beanie.platform.admin._common import who, who_of
from beanie.platform.admin._notebook_rights import (
    login_name_for,
    rights_profile_for,
)
from beanie.platform.admin._panel_sessions import PanelSessions
from beanie.platform.admin._security import (
    SCOPE_CSRF,
    SCOPE_PRINCIPAL,
    SCOPE_RENEW,
)
from beanie.platform.admin.embedded import CallableAuth
from tests.support.admin import (
    EMBEDDED_SECRET,
    UNIT_PANEL_COOKIE,
    UNIT_TAG,
    SessionClient,
    cookie_from_response,
    csrf_from_html,
    open_embedded_client,
    panel_cookie_of,
)
from tests.support.database import init_on, unique_database_name
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

COOKIE = UNIT_PANEL_COOKIE
SERVICE = "_beanie_admin"
SESSIONS = f"{SERVICE}_panel_sessions"


def _old_token(name: str) -> str:
    key = hmac.new(
        EMBEDDED_SECRET.encode(), b"beanie-admin:embedded-csrf", hashlib.sha256
    ).digest()
    return hmac.new(key, name.encode(), hashlib.sha256).hexdigest()


async def _session_rows(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [row async for row in db[SESSIONS].find({})]


def _scope_for(user: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "scheme": "http",
        "headers": [(b"x-site-user", user.encode())],
        **extra,
    }


def _sid_of(scope: dict[str, Any]) -> str:
    jar: SimpleCookie = SimpleCookie()
    jar.load(scope[SCOPE_RENEW])
    return jar[COOKIE].value


NB_ROLE = AccessRole(
    name="nb",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
    notebook_login="analysts",
)
READER_ROLE = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)


def _authenticator(
    db: AsyncDatabase[Any], resolver: Callable[[Any], Any]
) -> tuple[CallableAuth, PanelSessions]:
    sessions = PanelSessions(db, SERVICE, SessionSettings())

    async def get() -> PanelSessions:
        await asyncio.sleep(0)
        return sessions

    return CallableAuth(resolver, EMBEDDED_SECRET, get, tag=UNIT_TAG), sessions


@pytest.fixture
def people() -> dict[str, Principal]:
    return {
        "ann": Principal(name="ann", user_id="ann", roles=(ADMINISTRATOR,)),
        "bob": Principal(name="bob", user_id="bob", roles=(ADMINISTRATOR,)),
    }


@pytest.fixture
async def make_session_client(
    scratch_db: AsyncDatabase[Any], people: dict[str, Principal]
) -> AsyncIterator[Callable[..., Any]]:
    def resolve(request: Any) -> Principal | None:
        return people.get(request.headers.get("x-site-user", ""))

    async with AsyncExitStack() as stack:

        async def build(
            *, root_path: str = "", config: AdminConfig | None = None
        ) -> SessionClient:
            return await stack.enter_async_context(
                open_embedded_client(
                    scratch_db,
                    config=config,
                    auth=resolve,
                    host="site.example",
                    base_url="http://site.example",
                    root_path=root_path,
                    headers={"x-site-user": "ann"},
                )
            )

        yield build


async def test_first_request_creates_hashed_session_and_cookie(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_session_client()
    response = await client.get("/")
    assert response.status_code == 200
    morsel, line = cookie_from_response(response, panel_cookie_of(client.app))
    assert morsel is not None
    assert line is not None
    assert len(morsel.value) >= 43
    assert "ann" not in morsel.value
    assert "httponly" in line.lower()
    assert "samesite=lax" in line.lower()
    assert "path=/" in line.lower()
    assert "domain" not in line.lower()
    found = await _session_rows(scratch_db)
    assert len(found) == 1
    assert found[0]["person"] == "ann"
    assert morsel.value not in str(found[0])


async def test_cookie_is_secure_on_https_and_scoped_to_mount_path(
    make_session_client: Callable[..., Any],
) -> None:
    client = await make_session_client(root_path="/panel")
    response = await client.get("https://site.example/")
    _, line = cookie_from_response(response, panel_cookie_of(client.app))
    assert line is not None
    assert "secure" in line.lower()
    assert "path=/panel" in line.lower()


async def test_browsers_get_distinct_sessions_and_reuse_their_own(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    first = await make_session_client()
    second = await make_session_client()
    one_morsel, _ = cookie_from_response(
        await first.get("/"), panel_cookie_of(first.app)
    )
    two_morsel, _ = cookie_from_response(
        await second.get("/"), panel_cookie_of(first.app)
    )
    assert one_morsel is not None
    assert two_morsel is not None
    assert one_morsel.value != two_morsel.value
    assert len(await _session_rows(scratch_db)) == 2

    again = await first.get("/")
    assert cookie_from_response(again, panel_cookie_of(first.app))[0] is None
    assert len(await _session_rows(scratch_db)) == 2


async def test_csrf_token_is_bound_to_session_not_username(
    make_session_client: Callable[..., Any],
) -> None:
    first = await make_session_client()
    second = await make_session_client()
    one = csrf_from_html((await first.get("/")).text)
    two = csrf_from_html((await second.get("/")).text)
    assert one != two
    assert one != _old_token("ann")
    assert (
        await first.post("/logout", headers={"x-csrf-token": two})
    ).status_code == 403
    assert (
        await first.post(
            "/logout", headers={"x-csrf-token": _old_token("ann")}
        )
    ).status_code == 403
    accepted = await first.post(
        "/api/preview-nothing", headers={"x-csrf-token": one}
    )
    assert accepted.status_code == 404


async def test_logout_user_change_and_rights_change_rotate_or_end_session(
    make_session_client: Callable[..., Any],
    people: dict[str, Principal],
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await make_session_client()
    first = cookie_from_response(
        await client.get("/"), panel_cookie_of(client.app)
    )[0]
    assert first is not None

    people["ann"] = Principal(name="ann", user_id="ann", roles=(READER_ROLE,))
    changed = cookie_from_response(
        await client.get("/"), panel_cookie_of(client.app)
    )[0]
    assert changed is not None
    assert changed.value != first.value
    assert len(await _session_rows(scratch_db)) == 1

    switched = cookie_from_response(
        await client.get("/", headers={"x-site-user": "bob"}),
        panel_cookie_of(client.app),
    )[0]
    assert switched is not None
    assert switched.value != changed.value
    assert [row["person"] for row in await _session_rows(scratch_db)] == [
        "bob"
    ]

    people.pop("bob")
    ended = await client.get("/", headers={"x-site-user": "bob"})
    assert ended.status_code == 401
    _, line = cookie_from_response(ended, panel_cookie_of(client.app))
    assert line is not None
    assert "max-age=0" in line.lower()
    assert await _session_rows(scratch_db) == []


async def test_idle_and_absolute_expiry_and_ttl_index(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_session_client()
    first = cookie_from_response(
        await client.get("/"), panel_cookie_of(client.app)
    )[0]
    assert first is not None

    indexes = await scratch_db[SESSIONS].index_information()
    assert any(
        spec.get("expireAfterSeconds") == 0 and spec["key"] == [("expires", 1)]
        for spec in indexes.values()
    )

    await scratch_db[SESSIONS].update_many(
        {},
        {
            "$set": {
                "last_seen": dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
            }
        },
    )
    after_idle = cookie_from_response(
        await client.get("/"), panel_cookie_of(client.app)
    )[0]
    assert after_idle is not None
    assert after_idle.value != first.value

    await scratch_db[SESSIONS].update_many(
        {},
        {
            "$set": {
                "created": dt.datetime.now(dt.UTC) - dt.timedelta(hours=11)
            }
        },
    )
    after_abs = cookie_from_response(
        await client.get("/"), panel_cookie_of(client.app)
    )[0]
    assert after_abs is not None
    assert after_abs.value != after_idle.value


async def test_bearer_request_creates_no_session_and_needs_no_csrf(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_session_client()
    response = await client.get("/", headers={"authorization": "Bearer abc"})
    assert (
        cookie_from_response(response, panel_cookie_of(client.app))[0] is None
    )
    assert await _session_rows(scratch_db) == []
    post = await client.post(
        "/api/preview-nothing", headers={"authorization": "Bearer abc"}
    )
    assert post.status_code == 404


async def test_host_can_end_panel_session_immediately(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_session_client()
    await client.get("/")
    sid = client.cookies[panel_cookie_of(client.app)]

    class HostRequest:
        headers = {"cookie": f"{panel_cookie_of(client.app)}={sid}"}

    assert await end_panel_session(client.app, HostRequest()) is True
    assert await _session_rows(scratch_db) == []
    assert await end_panel_session(client.app, HostRequest()) is False


async def test_forged_cookie_is_replaced_and_strict_same_site_is_honored(
    make_session_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_session_client()
    response = await client.get(
        "/", headers={"cookie": f"{panel_cookie_of(client.app)}=forged-by-me"}
    )
    morsel, _ = cookie_from_response(response, panel_cookie_of(client.app))
    assert morsel is not None
    assert morsel.value != "forged-by-me"
    assert [row["_id"] for row in await _session_rows(scratch_db)] != [
        hashlib.sha256(b"forged-by-me").hexdigest()
    ]

    strict_client = await make_session_client(
        config=AdminConfig(
            run=RunMode.EMBEDDED,
            secret=EMBEDDED_SECRET,
            session=SessionSettings(same_site="strict"),
        )
    )
    _, line = cookie_from_response(
        await strict_client.get("/"), panel_cookie_of(client.app)
    )
    assert line is not None
    assert "samesite=strict" in line.lower()


def test_rights_hash_is_deterministic_across_hash_seeds() -> None:
    code = textwrap.dedent(
        """
        from beanie._hash import stable_hash
        from beanie._modes import Mode
        from beanie._rights import Right
        from beanie._rights_patterns import Name
        from beanie.platform.access import AccessRole, Collections, Principal

        role = AccessRole(
            name="r",
            mode=Mode.NO_DELETE,
            collections=Collections.ALL,
            exclude=(Name("audit"),),
            rights={Right.READ, Right.QUERY, Right.EDIT, Right.ASSISTANT, Right.MANAGE_USERS},
        )
        who = Principal(name="ann", user_id="ann", roles=(role,))
        print(stable_hash((who.roles, who.limit)))
        """
    )
    seen = set()
    for seed in ("1", "2", "3", "4"):
        done = subprocess.run(
            [sys.executable, "-c", code],
            env={
                "PYTHONHASHSEED": seed,
                "PYTHONPATH": os.pathsep.join(sys.path),
            },
            capture_output=True,
            text=True,
            check=True,
        )
        seen.add(done.stdout.strip())
    assert len(seen) == 1


async def test_state_key_and_host_managed_site_sessions(
    scratch_db: AsyncDatabase[Any], people: dict[str, Principal]
) -> None:
    def resolve(request: Any) -> Principal | None:
        return people.get(request.headers.get("x-site-user", ""))

    auth, _ = _authenticator(scratch_db, resolve)
    scope1 = _scope_for("ann")
    scope2 = _scope_for("ann")
    one = await auth.identify(scope1, {})
    two = await auth.identify(scope2, {})
    assert one is not None
    assert two is not None
    assert one.session
    assert two.session
    assert one.session != two.session
    assert one.session != scope1[SCOPE_CSRF]
    again_scope = _scope_for("ann")
    again = await auth.identify(
        again_scope, {"cookie": f"{COOKIE}={_sid_of(scope1)}"}
    )
    assert again is not None
    assert again.session == one.session
    assert who_of(SimpleNamespace(scope={SCOPE_PRINCIPAL: one})) == (
        "ann",
        one.session,
    )

    bearer = await auth.identify(
        _scope_for("ann"), {"authorization": "Bearer abc"}
    )
    assert bearer is not None
    assert bearer.session is None

    ids = iter(["site-42", "site-42", "site-99"])
    site_auth, _ = _authenticator(
        scratch_db,
        lambda request: Principal(
            name="ann",
            user_id="ann",
            roles=(ADMINISTRATOR,),
            session=next(ids),
        ),
    )
    sc1, sc2, sc3 = _scope_for("ann"), _scope_for("ann"), _scope_for("ann")
    s1 = await site_auth.identify(sc1, {})
    s2 = await site_auth.identify(sc2, {})
    s3 = await site_auth.identify(sc3, {})
    assert s1 is not None
    assert s2 is not None
    assert s3 is not None
    assert sc1.get(SCOPE_RENEW) is None
    assert s1.session == s2.session
    assert sc1[SCOPE_CSRF] == sc2[SCOPE_CSRF]
    assert s1.session != "site-42"
    assert "site-42" not in sc1[SCOPE_CSRF]
    assert s1.session != s3.session
    assert sc1[SCOPE_CSRF] != sc3[SCOPE_CSRF]

    with pytest.raises(AccessError, match="not empty") as caught:
        Principal(name="ann", session="")
    assert "session" in caught.value.beanie_hint


async def test_notebook_right_is_persisted_demoted_and_expired_in_store(
    scratch_db: AsyncDatabase[Any], people: dict[str, Principal]
) -> None:
    def resolve(request: Any) -> Principal | None:
        return people.get(request.headers.get("x-site-user", ""))

    people["ann"] = Principal(
        name="ann", user_id="ann", roles=(ADMINISTRATOR, NB_ROLE)
    )
    auth, sessions = _authenticator(scratch_db, resolve)
    first = await auth.identify(_scope_for("ann"), {})
    assert first is not None
    other = PanelSessions(scratch_db, SERVICE, SessionSettings())
    assert await other.notebook_held("ann") is True
    assert await other.notebook_held("bob") is False

    async def get_sessions() -> PanelSessions:
        await asyncio.sleep(0)
        return sessions

    allowed = notebook_right_check(
        SimpleNamespace(panel_sessions=get_sessions), RunMode.EMBEDDED
    )
    assert await allowed("ann") is True
    assert await allowed("bob") is False

    # Demotion via another browser
    people["ann"] = Principal(name="ann", user_id="ann", roles=(READER_ROLE,))
    await auth.identify(_scope_for("ann"), {})
    assert await other.notebook_held("ann") is False

    # Site session grants and demotes
    site_auth, _ = _authenticator(
        scratch_db,
        lambda r: Principal(
            name="ann", user_id="ann", roles=(NB_ROLE,), session="s-1"
        ),
    )
    await site_auth.identify(_scope_for("ann"), {})
    assert await other.notebook_held("ann") is True
    site_demote, _ = _authenticator(
        scratch_db,
        lambda r: Principal(
            name="ann", user_id="ann", roles=(READER_ROLE,), session="s-1"
        ),
    )
    await site_demote.identify(_scope_for("ann"), {})
    assert await other.notebook_held("ann") is False

    # Bearer demotion
    people["ann"] = Principal(name="ann", user_id="ann", roles=(NB_ROLE,))
    await auth.identify(_scope_for("ann"), {})
    assert await other.notebook_held("ann") is True
    people["ann"] = Principal(name="ann", user_id="ann", roles=(READER_ROLE,))
    await auth.identify(_scope_for("ann"), {"authorization": "Bearer abc"})
    assert await other.notebook_held("ann") is False

    # Nobody clears notebook right; ending a session clears notebook right
    people["ann"] = Principal(name="ann", user_id="ann", roles=(NB_ROLE,))
    g1_scope = _scope_for("ann")
    granted = await auth.identify(g1_scope, {})
    assert granted is not None
    assert await sessions.end(_sid_of(g1_scope)) is True
    assert await other.notebook_held("ann") is False

    g2_scope = _scope_for("ann")
    granted2 = await auth.identify(g2_scope, {})
    assert granted2 is not None
    people.pop("ann")
    assert (
        await auth.identify(
            _scope_for("ann"), {"cookie": f"{COOKIE}={_sid_of(g2_scope)}"}
        )
        is None
    )
    assert await other.notebook_held("ann") is False


async def test_session_settings_custom_time_limits_and_expiry(
    scratch_db: AsyncDatabase[Any],
) -> None:
    now = dt.datetime.now(dt.UTC)
    settings = SessionSettings(
        idle=dt.timedelta(minutes=5), absolute=dt.timedelta(hours=1)
    )
    sessions = PanelSessions(scratch_db, SERVICE, settings, clock=lambda: now)
    made = await sessions.start("ann", "r")
    await sessions.note_notebook("ann", True)
    assert await sessions.notebook_held("ann") is True

    later = PanelSessions(
        scratch_db,
        SERVICE,
        settings,
        clock=lambda: now + dt.timedelta(minutes=6),
    )
    assert await later.find(made.sid, "ann", "r") is None
    assert await later.notebook_held("ann") is False


async def test_unavailable_session_store_returns_503_without_cookie() -> None:
    db_name = unique_database_name("dead_sessions")
    dead: AsyncMongoClient[Any] = AsyncMongoClient(
        closed_dsn(db_name, timeout_ms=300)
    )
    try:
        app = create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            database=dead[db_name],
            auth=lambda r: Principal(
                name="ann", user_id="ann", roles=(ADMINISTRATOR,)
            ),
        )
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://site.example",
                headers={"x-site-user": "ann"},
            ) as client,
        ):
            response = await client.get("/")
    finally:
        await dead.close()
    assert response.status_code == 503
    assert cookie_from_response(response, panel_cookie_of(app))[0] is None


async def test_embedded_panel_sessions_and_notebook_rights_key_on_user_id_not_display_name(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["items"].insert_one({"name": "secret"})
    low_role = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    alice_admin = Principal.of(
        "alice", [NB_ROLE], user_id="uid-alice-admin", entered="site"
    )
    alice_attacker = Principal.of(
        "alice", [low_role], user_id="uid-alice-attacker", entered="site"
    )
    by_header = {
        "admin": alice_admin,
        "attacker": alice_attacker,
    }

    app = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=lambda req: by_header.get(req.headers.get("x-who", "")),
    )
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://site.example",
        ) as client,
    ):
        admin_res = await client.get("/", headers={"x-who": "admin"})
        assert admin_res.status_code == 200
        admin_sid, _ = cookie_from_response(admin_res, panel_cookie_of(app))
        assert admin_sid is not None

        # Attacker with same display name "alice" but different user_id visits.
        attacker_res = await client.get(
            "/",
            headers={
                "x-who": "attacker",
                "cookie": f"{panel_cookie_of(app)}={admin_sid}",
            },
        )
        assert attacker_res.status_code == 200
        attacker_sid, _ = cookie_from_response(
            attacker_res, panel_cookie_of(app)
        )
        # Attacker must NOT reuse admin's panel session cookie.
        assert attacker_sid is not None
        assert attacker_sid != admin_sid

        # Even with identical roles, a different user_id with the same display name
        # must NOT reuse the other person's panel session cookie.
        peer_one = Principal.of(
            "alice", [low_role], user_id="uid-peer-1", entered="site"
        )
        peer_two = Principal.of(
            "alice", [low_role], user_id="uid-peer-2", entered="site"
        )
        by_header["peer1"] = peer_one
        by_header["peer2"] = peer_two
        client.cookies.clear()
        p1_res = await client.get("/", headers={"x-who": "peer1"})
        assert p1_res.status_code == 200
        p1_sid, _ = cookie_from_response(p1_res, panel_cookie_of(app))
        assert p1_sid is not None
        client.cookies.clear()
        p2_res = await client.get(
            "/",
            headers={
                "x-who": "peer2",
                "cookie": f"{panel_cookie_of(app)}={p1_sid}",
            },
        )
        assert p2_res.status_code == 200
        p2_sid, _ = cookie_from_response(p2_res, panel_cookie_of(app))
        assert p2_sid is not None
        assert p2_sid != p1_sid

        sessions = await app.state.admin.panel_sessions()
        # Notebook rights rows must be keyed by user_id, never display name "alice".
        assert await sessions.notebook_held("uid-alice-admin") is True
        assert await sessions.notebook_held("uid-alice-attacker") is False
        assert await sessions.notebook_held("alice") is False

        # Admin's notebook login and rights profile must survive attacker's request.
        assert (
            await login_name_for(app.state.admin, RunMode.EMBEDDED)(
                "uid-alice-admin"
            )
            == "analysts"
        )
        admin_profile = await rights_profile_for(
            app.state.admin, RunMode.EMBEDDED
        )("uid-alice-admin")
        assert "items" in admin_profile

        rows = await _session_rows(scratch_db)
        assert all(row["person"] != "alice" for row in rows)
        assert any(row["person"] == "uid-alice-attacker" for row in rows)


class Item(Document):
    name: str = ""

    class Settings:
        name = "items"


async def test_embedded_owner_of_who_of_and_journal_key_on_user_id_not_display_name(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Item)
    await scratch_db["items"].insert_one({"name": "first"})
    writer_role = AccessRole(
        name="writer",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.CREATE, Right.EDIT},
    )
    alice_one = Principal.of(
        "alice", [writer_role], user_id="uid-alice-1", entered="site"
    )
    alice_two = Principal.of(
        "alice", [writer_role], user_id="uid-alice-2", entered="site"
    )
    # Notebook ownership and bearer provider-key keys must distinguish same-name users by user_id.
    req_one = SimpleNamespace(scope={SCOPE_PRINCIPAL: alice_one})
    req_two = SimpleNamespace(scope={SCOPE_PRINCIPAL: alice_two})
    assert who(req_one) == "uid-alice-1"
    assert who(req_two) == "uid-alice-2"
    assert who_of(req_one) == ("uid-alice-1", "")
    assert who_of(req_two) == ("uid-alice-2", "")

    # Journal attribution for an embedded write must record user_id, not display name.
    async with open_embedded_client(
        scratch_db, person=alice_two, models=[Item]
    ) as client:
        page = await client.get("/c/items/new")
        assert page.status_code == 200
        token = csrf_from_html(page.text)
        saved = await client.post(
            "/c/items/new/save",
            data={"mode": "json", "document": '{"name": "added-by-two"}'},
            headers={"x-csrf-token": token},
        )
        assert saved.status_code == 303

    entry = await scratch_db[journal_collection(SERVICE)].find_one(
        {"security": False, "collection": "items", "action": "insert"}
    )
    assert entry is not None
    assert entry["user"] == "uid-alice-2"
