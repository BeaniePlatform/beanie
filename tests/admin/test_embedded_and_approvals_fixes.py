"""Feature regression tests for U2b embedded panel and approvals fixes."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI, Request
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError
from starlette.testclient import TestClient

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import (
    AccessError,
    AdminSettingsError,
    AuthUnavailableError,
)
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._approvals import ACTIVE, WAITING, Approvals
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import (
    AdminConfig,
    admin_lifespan,
    create_admin_app,
)
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    EMBEDDED_SECRET,
    SERVER_SECRET,
    UNIT_TAG,
    AdminClient,
    csrf_from_html,
    mount_approval_pages,
)
from tests.support.database import (
    client_is_closed,
    dsn_with_database,
    init_on,
    server_dsn,
    unique_database_name,
)
from tests.support.servers import LOCALHOST, closed_dsn

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
NOW = dt.datetime.now(dt.UTC)


class RestartItem(Document):
    label: str = "one"

    class Settings:
        name = "restart_items"


def _embedded_resolver(request: Any) -> Principal:
    return Principal(name="ann", user_id="u-ann", roles=(ADMINISTRATOR,))


def _uri_without_database() -> str:
    parts = urlsplit(server_dsn())
    return urlunsplit(parts._replace(path="/"))


async def _sign_in(
    make_client: Callable[..., Any],
    username: str,
    **config_kwargs: Any,
) -> tuple[AdminClient, str]:
    options = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        **config_kwargs,
    )
    client: AdminClient = await make_client(options, signed_in=False)
    mount_approval_pages(client.app)
    token = login_csrf(SERVER_SECRET)
    entered = await client.post(
        "/login",
        data={"username": username, "password": PASSWORD},
        headers={"x-csrf-token": token},
    )
    assert entered.status_code == 303
    page = await client.get("/admin/approvals")
    assert page.status_code == 200
    csrf = csrf_from_html(page.text)
    assert csrf
    return client, csrf


async def _seed_waiting(
    approvals: Approvals, subject: str = "sub-1", email: str = "new@firm.test"
) -> Any:
    return await approvals.request(
        "okta", subject, email, now=NOW, user_id=None
    )


async def _approval_journal_entries(
    db: AsyncDatabase[Any],
) -> list[dict[str, Any]]:
    collection = db[journal_collection("_beanie_admin")]
    return [
        row async for row in collection.find({"action": "approve_account"})
    ]


# --------------------------------------------------------------------- U2b-011


async def test_approvals_never_preselects_admin_when_default_role_missing(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY, Right.EDIT, Right.CREATE}),
    )
    support = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await accounts.create_role(editor)
    await accounts.create_role(support)
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)

    approvals = Approvals(scratch_db)
    waiting = await _seed_waiting(approvals)

    boss, csrf = await _sign_in(make_client, "boss")
    page = await boss.get("/admin/approvals")
    assert page.status_code == 200
    assert '<option value="admin" selected' not in page.text
    assert (
        '<option value="" disabled selected>Choose a role...</option>'
        in page.text
    )
    assert '<option value="admin">admin</option>' in page.text

    empty_submit = await boss.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": ""},
        headers={"x-csrf-token": csrf},
    )
    assert empty_submit.status_code == 400
    assert "choose a role" in empty_submit.text.lower()
    assert "support" in empty_submit.text
    assert await approvals.state("okta", "sub-1", now=NOW) == WAITING
    assert await _approval_journal_entries(scratch_db) == []

    missing_submit = await boss.post(
        "/admin/approvals/approve",
        data={"id": waiting.id},
        headers={"x-csrf-token": csrf},
    )
    assert missing_submit.status_code == 400
    assert "choose a role" in missing_submit.text.lower()
    assert "support" in missing_submit.text
    assert await approvals.state("okta", "sub-1", now=NOW) == WAITING
    assert await _approval_journal_entries(scratch_db) == []

    explicit_submit = await boss.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": "support"},
        headers={"x-csrf-token": csrf},
    )
    assert explicit_submit.status_code == 303
    assert await approvals.state("okta", "sub-1", now=NOW) == ACTIVE
    assert len(await _approval_journal_entries(scratch_db)) == 1


async def test_approvals_non_admin_never_preselects_first_role_when_default_missing(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    desk = AccessRole(
        name="desk",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.APPROVE_ACCOUNTS}),
    )
    guest = AccessRole(
        name="guest",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    await accounts.create_role(desk)
    await accounts.create_role(guest)
    await accounts.create_user("dora", [desk.name], password=PASSWORD)

    approvals = Approvals(scratch_db)
    await _seed_waiting(approvals, subject="sub-2", email="guest@firm.test")

    dora, _ = await _sign_in(make_client, "dora")
    page = await dora.get("/admin/approvals")
    assert page.status_code == 200
    assert '<option value="desk" selected' not in page.text
    assert '<option value="guest" selected' not in page.text
    assert (
        '<option value="" disabled selected>Choose a role...</option>'
        in page.text
    )


@pytest.mark.parametrize("default_role", ["admin", "analyst"])
async def test_approvals_non_admin_does_not_preselect_when_default_exists_but_not_offered(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    default_role: str,
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    desk = AccessRole(
        name="desk",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.APPROVE_ACCOUNTS}),
    )
    guest = AccessRole(
        name="guest",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    analyst = AccessRole(
        name="analyst",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.NOTEBOOK}),
        notebook_login="analysts",
    )
    await accounts.create_role(desk)
    await accounts.create_role(guest)
    await accounts.create_role(analyst)
    await accounts.create_user("dora", [desk.name], password=PASSWORD)

    approvals = Approvals(scratch_db)
    await _seed_waiting(
        approvals, subject="sub-4", email="unoffered@firm.test"
    )

    dora, _ = await _sign_in(
        make_client, "dora", approval_default_role=default_role
    )
    page = await dora.get("/admin/approvals")
    assert page.status_code == 200
    assert f'<option value="{default_role}"' not in page.text
    assert '<option value="desk" selected' not in page.text
    assert '<option value="guest" selected' not in page.text
    assert (
        '<option value="" disabled selected>Choose a role...</option>'
        in page.text
    )


async def test_approvals_empty_default_role_renders_placeholder_without_preselecting_admin(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await accounts.create_role(viewer)
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)

    approvals = Approvals(scratch_db)
    await _seed_waiting(
        approvals, subject="sub-5", email="empty-def@firm.test"
    )

    boss, _ = await _sign_in(make_client, "boss", approval_default_role="")
    page = await boss.get("/admin/approvals")
    assert page.status_code == 200
    assert '<option value="admin" selected' not in page.text
    assert '<option value="viewer" selected' not in page.text
    assert (
        '<option value="" disabled selected>Choose a role...</option>'
        in page.text
    )


async def test_approvals_preselects_configured_default_role_when_present(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await accounts.create_role(viewer)
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)

    approvals = Approvals(scratch_db)
    await _seed_waiting(approvals, subject="sub-3", email="ok@firm.test")

    boss, _ = await _sign_in(make_client, "boss")
    page = await boss.get("/admin/approvals")
    assert page.status_code == 200
    assert '<option value="viewer" selected>' in page.text
    assert '<option value="admin" selected' not in page.text
    assert "Choose a role..." not in page.text


# --------------------------------------------------------------------- U2b-002


async def test_embedded_uri_panel_survives_same_loop_lifespan_restart() -> (
    None
):
    db_name = unique_database_name("emb_restart_loop")
    setup_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        setup_db = setup_client[db_name]
        await init_on(setup_db, RestartItem, skip_indexes=True)
        panel = create_admin_app(
            AdminConfig(
                run=RunMode.EMBEDDED,
                secret=EMBEDDED_SECRET,
                mode=Mode.FULL,
            ),
            uri=dsn_with_database(db_name),
            auth=_embedded_resolver,
            models=[RestartItem],
        )
        site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
        site.mount("/admin", panel)

        async with LifespanManager(site):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=site),
                base_url=f"http://{LOCALHOST}",
            ) as client:
                home = await client.get("/admin/")
                assert home.status_code == 200
                assert (await client.get("/admin/ready")).status_code == 200
                store_before = await panel.state.admin.chat_store()
                assert await store_before.get("ann", "chat-r1") is None
            first_client = panel.state.admin.client
            assert first_client is not None

        assert await client_is_closed(first_client)

        async with LifespanManager(site):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=site),
                base_url=f"http://{LOCALHOST}",
            ) as client:
                home = await client.get("/admin/")
                assert home.status_code == 200
                assert (await client.get("/admin/ready")).status_code == 200
                csrf = csrf_from_html(home.text)
                assert csrf
                created = await client.post(
                    "/admin/c/restart_items/new/save",
                    data={"mode": "json", "document": '{"label": "after"}'},
                    headers={
                        "x-csrf-token": csrf,
                        "Origin": f"http://{LOCALHOST}",
                    },
                )
                assert created.status_code == 303
                store_after = await panel.state.admin.chat_store()
                assert await store_after.get("ann", "chat-r2") is None
            second_client = panel.state.admin.client
            assert second_client is not None
            assert second_client is not first_client

        assert await client_is_closed(second_client)
        assert (
            await setup_db["restart_items"].count_documents({"label": "after"})
            == 1
        )
        assert (
            await setup_db[
                journal_collection("_beanie_admin")
            ].count_documents({"collection": "restart_items"})
            == 1
        )
    finally:
        await setup_client.drop_database(db_name)
        await setup_client.close()


async def test_server_uri_panel_survives_lifespan_restart_with_accounts_and_journal() -> (
    None
):
    db_name = unique_database_name("srv_restart_loop")
    setup_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        setup_db = setup_client[db_name]
        await init_on(setup_db, RestartItem, skip_indexes=True)
        accounts = Accounts(setup_db)
        await accounts._start(indexes=True)
        await accounts.create_user(
            "boss", [ADMINISTRATOR.name], password=PASSWORD
        )

        panel = create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                secure_cookies=False,
                mode=Mode.FULL,
            ),
            uri=dsn_with_database(db_name),
            models=[RestartItem],
        )

        async with LifespanManager(panel):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=panel),
                base_url=f"http://{LOCALHOST}",
            ) as client:
                entered = await client.post(
                    "/login",
                    data={"username": "boss", "password": PASSWORD},
                    headers={
                        "x-csrf-token": login_csrf(SERVER_SECRET),
                        "Origin": f"http://{LOCALHOST}",
                    },
                )
                assert entered.status_code == 303
                assert (await client.get("/")).status_code == 200
            first_client = panel.state.admin.client
            assert first_client is not None

        assert await client_is_closed(first_client)

        async with LifespanManager(panel):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=panel),
                base_url=f"http://{LOCALHOST}",
            ) as client:
                entered = await client.post(
                    "/login",
                    data={"username": "boss", "password": PASSWORD},
                    headers={
                        "x-csrf-token": login_csrf(SERVER_SECRET),
                        "Origin": f"http://{LOCALHOST}",
                    },
                )
                assert entered.status_code == 303
                home = await client.get("/")
                assert home.status_code == 200
                assert (await client.get("/ready")).status_code == 200
                csrf = csrf_from_html(home.text)
                assert csrf
                created = await client.post(
                    "/c/restart_items/new/save",
                    data={"mode": "json", "document": '{"label": "srv"}'},
                    headers={
                        "x-csrf-token": csrf,
                        "Origin": f"http://{LOCALHOST}",
                    },
                )
                assert created.status_code == 303
                store_after = await panel.state.admin.chat_store()
                assert await store_after.get("boss", "chat-srv") is None
            second_client = panel.state.admin.client
            assert second_client is not None
            assert second_client is not first_client

        assert await client_is_closed(second_client)
        assert (
            await setup_db["restart_items"].count_documents({"label": "srv"})
            == 1
        )
        assert (
            await setup_db[
                journal_collection("_beanie_admin")
            ].count_documents({"collection": "restart_items"})
            == 1
        )
    finally:
        await setup_client.drop_database(db_name)
        await setup_client.close()


def test_embedded_uri_panel_survives_testclient_restart() -> None:
    db_name = unique_database_name("emb_restart_tc")
    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        uri=dsn_with_database(db_name),
        auth=_embedded_resolver,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    with TestClient(site, base_url=f"http://{LOCALHOST}") as client:
        assert client.get("/admin/").status_code == 200
        assert client.get("/admin/ready").status_code == 200
        first_client = panel.state.admin.client
        assert first_client is not None

    with TestClient(site, base_url=f"http://{LOCALHOST}") as client:
        assert client.get("/admin/").status_code == 200
        assert client.get("/admin/ready").status_code == 200
        second_client = panel.state.admin.client
        assert second_client is not None
        assert second_client is not first_client


async def test_embedded_uri_panel_non_admin_saved_queries_survive_lifespan_restart() -> (
    None
):
    reader_role = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )

    def resolve_reader(request: Any) -> Principal:
        return Principal(name="nora", user_id="u-nora", roles=(reader_role,))

    db_name = unique_database_name("emb_restart_reader")
    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        uri=dsn_with_database(db_name),
        auth=resolve_reader,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    async with LifespanManager(site):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as client:
            assert (await client.get("/admin/")).status_code == 200
            assert (await client.get("/admin/query")).status_code == 200
        reader_store_before = panel.state.admin.readers.of("nora", False)
        await reader_store_before.refresh(0)
        first_client = panel.state.admin.client
        assert first_client is not None

    assert await client_is_closed(first_client)

    async with LifespanManager(site):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as client:
            assert (await client.get("/admin/")).status_code == 200
            assert (await client.get("/admin/query")).status_code == 200
        reader_store_after = panel.state.admin.readers.of("nora", False)
        assert reader_store_after is not reader_store_before
        await reader_store_after.refresh(0)
        second_client = panel.state.admin.client
        assert second_client is not None
        assert second_client is not first_client

    assert await client_is_closed(second_client)


# --------------------------------------------------------------------- U2b-003


def test_embedded_panel_without_database_or_uri_fails_at_creation() -> None:
    with pytest.raises(AdminSettingsError, match="no database") as caught:
        create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            auth=_embedded_resolver,
        )
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "database=" in hint
    assert "uri=" in hint
    assert "database_name=" in hint


@pytest.mark.parametrize("database_name", [None, "", "   "])
def test_embedded_panel_with_uri_missing_database_name_fails_at_creation(
    database_name: str | None,
) -> None:
    with pytest.raises(AdminSettingsError, match="no database") as caught:
        create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            uri=_uri_without_database(),
            database_name=database_name,
            auth=_embedded_resolver,
        )
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "database_name=" in hint
    assert "uri=" in hint
    assert "database=" in hint


async def test_embedded_panel_with_uri_and_database_name_succeeds() -> None:
    db_name = unique_database_name("emb_named")
    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        uri=_uri_without_database(),
        database_name=db_name,
        auth=_embedded_resolver,
    )
    async with (
        LifespanManager(panel),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=panel),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/ready")).status_code == 200


def test_embedded_panel_accepts_srv_uri_with_database_without_dns() -> None:
    srv_with_db = urlunsplit(
        ("mongodb+srv", "nonexistent.invalid", "/shop", "", "")
    )
    srv_without_db = urlunsplit(
        ("mongodb+srv", "nonexistent.invalid", "/", "", "")
    )
    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        uri=srv_with_db,
        auth=_embedded_resolver,
    )
    assert panel is not None

    with pytest.raises(AdminSettingsError, match="no database") as caught:
        create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            uri=srv_without_db,
            auth=_embedded_resolver,
        )
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "uri=" in hint


def test_embedded_panel_wraps_invalid_uri_in_admin_settings_error() -> None:
    with pytest.raises(
        AdminSettingsError, match="invalid connection string"
    ) as caught:
        create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            uri="not-a-uri",
            auth=_embedded_resolver,
        )
    assert isinstance(caught.value.__cause__, PyMongoError)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "database=" in hint


async def test_embedded_auth_unavailable_503_logs_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_name = unique_database_name("emb_unavail")
    panel = create_admin_app(
        AdminConfig(
            run=RunMode.EMBEDDED,
            secret=EMBEDDED_SECRET,
            connect_timeout_ms=200,
        ),
        uri=closed_dsn(db_name, timeout_ms=200),
        auth=_embedded_resolver,
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        async with LifespanManager(panel):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=panel),
                base_url=f"http://{LOCALHOST}",
            ) as client:
                response = await client.get("/")
            cause = panel.state.admin.error
    assert response.status_code == 503
    assert (
        "the login cannot be checked now, try again in a moment"
        in response.text
    )
    assert cause is not None
    assert cause.strip()
    warning_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "beanie.platform.admin"
        and record.levelno >= logging.WARNING
    ]
    assert warning_messages
    assert any(cause in message for message in warning_messages)


# ------------------------------------------------------------ #1325 A (S2-310)


@pytest.mark.parametrize(
    "session, headers",
    [
        pytest.param(None, {}, id="panel-session"),
        pytest.param("host-1", {}, id="host-session"),
        pytest.param(
            None,
            {"authorization": "Bearer tok-123"},
            id="bearer-token",
        ),
    ],
)
async def test_embedded_principal_without_user_id_is_refused_with_hint(
    scratch_db: AsyncDatabase[Any],
    session: str | None,
    headers: dict[str, str],
) -> None:
    def resolver_missing_id(request: Any) -> Principal:
        return Principal(name="pat", roles=(ADMINISTRATOR,), session=session)

    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=resolver_missing_id,
    )
    async with (
        LifespanManager(panel),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=panel),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        with pytest.raises(AdminSettingsError, match="user_id") as caught:
            await client.get("/", headers=headers)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "user_id" in hint
    assert 'Principal(name="pat", user_id="u-123")' in hint


@pytest.mark.parametrize("bad_id", ["", " ", "\t\n"])
def test_principal_rejects_empty_and_whitespace_user_id(bad_id: str) -> None:
    with pytest.raises(AccessError, match="user_id") as caught:
        Principal(name="pat", user_id=bad_id)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "user_id" in hint


async def test_embedded_principal_with_user_id_stores_session_under_user_id(
    scratch_db: AsyncDatabase[Any],
) -> None:
    def resolver_with_id(request: Any) -> Principal:
        return Principal(name="pat", user_id="u-123", roles=(ADMINISTRATOR,))

    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=resolver_with_id,
    )
    async with (
        LifespanManager(panel),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=panel),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        response = await client.get("/")
    assert response.status_code == 200
    sessions = [
        row
        async for row in scratch_db["_beanie_admin_panel_sessions"].find({})
    ]
    assert len(sessions) == 1
    assert sessions[0]["person"] == "u-123"
    notebooks = [
        row
        async for row in scratch_db[
            "_beanie_admin_panel_notebook_rights"
        ].find({})
    ]
    assert len(notebooks) == 1
    assert notebooks[0]["person"] == "u-123"


# ------------------------------------------------------- #1357 A (U2b-001/005)


def test_end_panel_sessions_exported_from_admin_and_embedded() -> None:
    from beanie.platform.admin import end_panel_session, end_panel_sessions
    from beanie.platform.admin.embedded import (
        end_panel_session as embedded_end_one,
    )
    from beanie.platform.admin.embedded import (
        end_panel_sessions as embedded_end_all,
    )

    assert end_panel_session is embedded_end_one
    assert end_panel_sessions is embedded_end_all


async def test_end_panel_sessions_from_host_logout_revokes_all_user_sessions(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from beanie.platform.admin import end_panel_sessions

    people = {
        "u-ann": Principal(
            name="ann", user_id="u-ann", roles=(ADMINISTRATOR,)
        ),
        "u-bob": Principal(
            name="bob", user_id="u-bob", roles=(ADMINISTRATOR,)
        ),
    }

    def resolve(request: Any) -> Principal | None:
        return people.get(request.headers.get("x-site-user", ""))

    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=resolve,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    @site.post("/logout")
    async def host_logout(user_id: str) -> dict[str, int]:
        removed = await end_panel_sessions(panel, user_id=user_id)
        return {"removed": removed}

    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as ann_browser_1,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as ann_browser_2,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as bob_browser,
    ):
        assert (
            await ann_browser_1.get(
                "/admin/", headers={"x-site-user": "u-ann"}
            )
        ).status_code == 200
        assert (
            await ann_browser_2.get(
                "/admin/", headers={"x-site-user": "u-ann"}
            )
        ).status_code == 200
        assert (
            await bob_browser.get("/admin/", headers={"x-site-user": "u-bob"})
        ).status_code == 200

        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-ann"}
            )
            == 2
        )
        assert (
            await scratch_db[
                "_beanie_admin_panel_notebook_rights"
            ].count_documents({"person": "u-ann"})
            == 1
        )

        logout = await ann_browser_1.post(
            "/logout", params={"user_id": "u-ann"}
        )
        assert logout.status_code == 200
        assert logout.json() == {"removed": 2}

        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-ann"}
            )
            == 0
        )
        assert (
            await scratch_db[
                "_beanie_admin_panel_notebook_rights"
            ].count_documents({"person": "u-ann"})
            == 0
        )
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-bob"}
            )
            == 1
        )
        assert (
            await scratch_db[
                "_beanie_admin_panel_notebook_rights"
            ].count_documents({"person": "u-bob"})
            == 1
        )

        again = await ann_browser_1.post(
            "/logout", params={"user_id": "u-ann"}
        )
        assert again.status_code == 200
        assert again.json() == {"removed": 0}
        assert await end_panel_sessions(panel, user_id="u-unknown") == 0


async def test_end_panel_session_returns_false_without_panel_cookie(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from beanie.platform.admin import end_panel_session

    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=_embedded_resolver,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    @site.post("/logout")
    async def host_logout(request: Request) -> dict[str, bool]:
        return {"ended": await end_panel_session(panel, request)}

    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        assert (await client.get("/admin/")).status_code == 200
        # Host /logout is outside /admin so browser does not send beanie_panel_sid.
        reply = await client.post("/logout")
        assert reply.status_code == 200
        assert reply.json() == {"ended": False}


async def test_end_panel_sessions_clears_notebook_rights_without_panel_session(
    scratch_db: AsyncDatabase[Any],
) -> None:
    from beanie.platform.admin import end_panel_sessions

    def resolve(request: Any) -> Principal:
        return Principal(
            name="pat",
            user_id="u-site-only",
            roles=(ADMINISTRATOR,),
            session="host-session-1",
        )

    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=resolve,
    )
    async with (
        LifespanManager(panel),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=panel),
            base_url=f"http://{LOCALHOST}",
        ) as client,
    ):
        assert (await client.get("/")).status_code == 200
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-site-only"}
            )
            == 0
        )
        assert (
            await scratch_db[
                "_beanie_admin_panel_notebook_rights"
            ].count_documents({"person": "u-site-only"})
            == 1
        )
        assert await end_panel_sessions(panel, user_id="u-site-only") == 0
        assert (
            await scratch_db[
                "_beanie_admin_panel_notebook_rights"
            ].count_documents({"person": "u-site-only"})
            == 0
        )


async def test_end_panel_sessions_raises_unavailable_when_store_is_down() -> (
    None
):
    from beanie.platform.admin import SessionSettings, end_panel_sessions
    from beanie.platform.admin._panel_sessions import PanelSessions

    db_name = unique_database_name("end_all_down")
    dead: AsyncMongoClient[Any] = AsyncMongoClient(
        closed_dsn(db_name, timeout_ms=200)
    )
    try:
        panel = create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            database=dead[db_name],
            auth=_embedded_resolver,
        )
        with pytest.raises(AuthUnavailableError):
            await end_panel_sessions(panel, user_id="u-ann")

        sessions = PanelSessions(
            dead[db_name], "_beanie_admin", SessionSettings()
        )
        with pytest.raises(
            AuthUnavailableError, match="sessions of the panel"
        ) as caught:
            await sessions.end_all("u-ann")
        assert caught.value.beanie_hint is not None
        assert "Try again" in caught.value.beanie_hint
    finally:
        await dead.close()


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "login",
        "../login",
        "//evil.example/login",
        "/\\evil.example",
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,hi",
        "ftp://example.com/login",
        "https://",
        "http:///login",
        "/login\r\nSet-Cookie: a=b",
        "/login\nX-Injected: 1",
    ],
)
def test_admin_config_rejects_unsafe_login_url(bad_url: str) -> None:
    from beanie.platform.admin._panel_sessions import (
        PanelSessions,
        SessionSettings,
    )
    from beanie.platform.admin.embedded import CallableAuth

    with pytest.raises(AdminSettingsError, match="login_url") as caught:
        AdminConfig(
            run=RunMode.EMBEDDED,
            secret=EMBEDDED_SECRET,
            login_url=bad_url,
        )
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "login_url" in hint

    import asyncio

    async def _no_sessions() -> PanelSessions:
        await asyncio.sleep(0)
        raise AssertionError("not called")

    with pytest.raises(AdminSettingsError, match="login_url") as direct:
        CallableAuth(
            lambda request: None,
            EMBEDDED_SECRET,
            _no_sessions,
            SessionSettings(),
            tag=UNIT_TAG,
            login_url=bad_url,
        )
    assert direct.value.beanie_hint is not None
    assert "login_url" in direct.value.beanie_hint


@pytest.mark.parametrize(
    "good_url",
    [
        None,
        "/login",
        "/auth/sign-in?src=panel",
        "https://sso.example.com/login",
        "http://auth.example.com:8000/login",
    ],
)
def test_admin_config_accepts_safe_login_url(good_url: str | None) -> None:
    config = AdminConfig(
        run=RunMode.EMBEDDED,
        secret=EMBEDDED_SECRET,
        login_url=good_url,
    )
    assert config.login_url == good_url


async def test_embedded_login_url_redirects_html_htmx_and_keeps_api_401(
    scratch_db: AsyncDatabase[Any],
) -> None:
    signed_in = {"active": False}

    def resolve(request: Any) -> Principal | None:
        if not signed_in["active"]:
            return None
        return Principal(name="ann", user_id="u-ann", roles=(ADMINISTRATOR,))

    panel = create_admin_app(
        AdminConfig(
            run=RunMode.EMBEDDED,
            secret=EMBEDDED_SECRET,
            login_url="/login",
        ),
        database=scratch_db,
        auth=resolve,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
            follow_redirects=False,
        ) as client,
    ):
        browser_accept = (
            "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        )
        html_reply = await client.get(
            "/admin/c/items?page=2",
            headers={"accept": browser_accept},
        )
        assert html_reply.status_code == 303
        assert (
            html_reply.headers["location"]
            == "/login?next=%2Fadmin%2Fc%2Fitems%3Fpage%3D2"
        )
        assert "hx-redirect" not in html_reply.headers

        htmx_reply = await client.get(
            "/admin/c/items?page=2",
            headers={"hx-request": "true", "accept": browser_accept},
        )
        assert htmx_reply.status_code == 200
        assert (
            htmx_reply.headers["hx-redirect"]
            == "/login?next=%2Fadmin%2Fc%2Fitems%3Fpage%3D2"
        )
        assert "location" not in htmx_reply.headers

        htmx_post = await client.post(
            "/admin/c/items/new/save",
            headers={"hx-request": "true"},
        )
        assert htmx_post.status_code == 200
        assert (
            htmx_post.headers["hx-redirect"]
            == "/login?next=%2Fadmin%2Fc%2Fitems%2Fnew%2Fsave"
        )

        api_reply = await client.get("/admin/api/v1/status")
        assert api_reply.status_code == 401
        assert "location" not in api_reply.headers
        assert "hx-redirect" not in api_reply.headers

        api_html_accept = await client.get(
            "/admin/api/v1/status",
            headers={"accept": "text/html"},
        )
        assert api_html_accept.status_code == 401
        assert "location" not in api_html_accept.headers
        assert "hx-redirect" not in api_html_accept.headers

        plain_post = await client.post("/admin/c/items/new/save")
        assert plain_post.status_code == 401
        assert "location" not in plain_post.headers
        assert "hx-redirect" not in plain_post.headers

        plain_post_html = await client.post(
            "/admin/c/items/new/save",
            headers={"accept": "text/html"},
        )
        assert plain_post_html.status_code == 401
        assert "location" not in plain_post_html.headers
        assert "hx-redirect" not in plain_post_html.headers

        json_reply = await client.get(
            "/admin/",
            headers={"accept": "application/json"},
        )
        assert json_reply.status_code == 401
        assert "location" not in json_reply.headers
        assert "hx-redirect" not in json_reply.headers

        # Sign in to get a real panel cookie, then sign out and verify stale cookie is cleared on redirect.
        signed_in["active"] = True
        entered = await client.get("/admin/", headers={"accept": "text/html"})
        assert entered.status_code == 200
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-ann"}
            )
            == 1
        )

        signed_in["active"] = False
        expired_reply = await client.get(
            "/admin/",
            headers={"accept": "text/html"},
        )
        assert expired_reply.status_code == 303
        assert expired_reply.headers["location"] == "/login?next=%2Fadmin%2F"
        assert "Max-Age=0" in expired_reply.headers.get("set-cookie", "")
        assert (
            await scratch_db["_beanie_admin_panel_sessions"].count_documents(
                {"person": "u-ann"}
            )
            == 0
        )


async def test_embedded_login_url_with_existing_query_uses_ampersand(
    scratch_db: AsyncDatabase[Any],
) -> None:
    panel = create_admin_app(
        AdminConfig(
            run=RunMode.EMBEDDED,
            secret=EMBEDDED_SECRET,
            login_url="/login?from=panel",
        ),
        database=scratch_db,
        auth=lambda request: None,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
            follow_redirects=False,
        ) as client,
    ):
        reply = await client.get("/admin/", headers={"accept": "text/html"})
        assert reply.status_code == 303
        assert (
            reply.headers["location"] == "/login?from=panel&next=%2Fadmin%2F"
        )


async def test_embedded_without_login_url_preserves_401_for_html_and_htmx(
    scratch_db: AsyncDatabase[Any],
) -> None:
    panel = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=lambda request: None,
    )
    site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
    site.mount("/admin", panel)

    async with (
        LifespanManager(site),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=site),
            base_url=f"http://{LOCALHOST}",
            follow_redirects=False,
        ) as client,
    ):
        html_reply = await client.get(
            "/admin/", headers={"accept": "text/html"}
        )
        assert html_reply.status_code == 401
        assert "location" not in html_reply.headers
        assert "hx-redirect" not in html_reply.headers

        htmx_reply = await client.get(
            "/admin/", headers={"hx-request": "true", "accept": "text/html"}
        )
        assert htmx_reply.status_code == 401
        assert "location" not in htmx_reply.headers
        assert "hx-redirect" not in htmx_reply.headers


# ------------------------------------------------------- #1358 A (U2b-012)


async def test_approvals_nav_link_and_routes_are_hidden_in_beta_1(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)
    await _seed_waiting(Approvals(scratch_db))

    options = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
    )
    client: AdminClient = await make_client(options, signed_in=False)
    token = login_csrf(SERVER_SECRET)
    entered = await client.post(
        "/login",
        data={"username": "boss", "password": PASSWORD},
        headers={"x-csrf-token": token},
    )
    assert entered.status_code == 303

    home = await client.get("/")
    assert home.status_code == 200
    assert "admin/approvals" not in home.text

    users_page = await client.get("/admin/users")
    assert users_page.status_code == 200
    assert "admin/approvals" not in users_page.text
    csrf = csrf_from_html(users_page.text)
    assert csrf

    assert (await client.get("/admin/approvals")).status_code == 404
    for action in ("approve", "reject", "restore"):
        reply = await client.post(
            f"/admin/approvals/{action}",
            data={"id": "waiting-1"},
            headers={"x-csrf-token": csrf},
        )
        assert reply.status_code == 404
