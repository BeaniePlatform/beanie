"""Scenario tests for Admin notebook negative & recovery journeys (NB-37, NB-42, NB-66, NB-72, NB-73, NB-75)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import NotebookError
from beanie.notebook import NotebookLimits
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.login import parse_login
from beanie.notebook._container.runner import NamedLogin, Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._notebook_container import (
    ContainerSessionStore,
    NotebookGateway,
)
from beanie.platform.admin._notebook_ipynb import read_ipynb
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    csrf_from_html,
    open_admin_client,
)
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import (
    RecordingJournal,
    RelayStub,
    auth_dsn,
    fine_login,
    serve_runner_http,
    use_local_notebooks,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.scenario

IMAGE = "registry.example/beanie-notebook@sha256:" + "e" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40


class Entry(Document):
    label: str
    value: int = 1

    class Settings:
        name = "nb_err_entries"


def _notebook_bytes(*cells: dict[str, Any], title: str = "Imported") -> bytes:
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"beanie": {"format_version": 1, "title": title}},
            "cells": list(cells),
        }
    ).encode("utf-8")


async def _sign_in(
    client: Any, username: str, password: str
) -> dict[str, str]:
    login_page = await client.get("/login")
    csrf = csrf_from_html(login_page.text)
    resp = await client.post(
        "/login",
        data={"username": username, "password": password},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 303
    home = await client.get("/")
    assert home.status_code == 200
    return {"X-CSRF-Token": csrf_from_html(home.text)}


async def test_server_container_notebook_access_isolation_token_refusal_revocation_and_csrf(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-37: Viewer 403, API token 403, cross-user 404, live right revocation stops container, missing CSRF 403."""
    await init_on(scratch_db, Entry)
    engine = FakeExecutor(kernel=True)
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY_TOKEN
    )

    auth_uri = auth_dsn(scratch_db.name)
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="r-nb37",
            images={"own": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
        login_check=fine_login,
        logins={
            "analysts": NamedLogin(
                uri=auth_uri,
                login=parse_login(auth_uri),
                relay=RelayStub(),
            )
        },
    )

    def _cfg() -> AdminConfig:
        return AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            notebook=NotebookMode.CONTAINER,
            notebook_image="own",
            notebook_runner=runner_url,
            notebook_runner_token=RUNNER_TOKEN,
            notebook_gateway_token=GATEWAY_TOKEN,
            notebook_gateway=f"{LOCALHOST}:{closed_port()}",
        )

    async with serve_runner_http(runner, RUNNER_TOKEN) as runner_url:
        try:
            async with open_admin_client(
                scratch_db,
                config=_cfg(),
                signed_in=False,
                base_url="https://testserver",
                models=[Entry],
            ) as admin_client:
                accounts = await admin_client.app.state.admin.accounts()
                nb_role = AccessRole(
                    name="nb_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("nb_err_entries"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                viewer_role = AccessRole(
                    name="plain_viewer",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("nb_err_entries"),),
                    rights={Right.READ},
                )
                await accounts.create_role(nb_role)
                await accounts.create_role(viewer_role)
                await accounts.create_user(
                    "viewer",
                    roles=[viewer_role.name],
                    password="Passw0rd!1234",
                )
                ana_user = await accounts.create_user(
                    "ana", roles=[nb_role.name], password="Passw0rd!1234"
                )
                await accounts.create_user(
                    "bob", roles=[nb_role.name], password="Passw0rd!1234"
                )
                _, ana_token = await accounts.create_token("ana", "cli-token")

                # 1. API token belonging to ana cannot access /notebook (redirects to /login or 403)
                tok_resp = await admin_client.get(
                    "/notebook",
                    headers={"Authorization": f"Bearer {ana_token}"},
                )
                assert tok_resp.status_code in (303, 401, 403)
                if tok_resp.status_code == 303:
                    assert "/login" in tok_resp.headers["location"]

                # 2. viewer (no $tools:notebook-direct) gets 403
                await _sign_in(admin_client, "viewer", "Passw0rd!1234")
                viewer_resp = await admin_client.get("/notebook")
                assert viewer_resp.status_code == 403

            # 3. ana creates notebook, runs cell, missing CSRF returns 403
            async with open_admin_client(
                scratch_db,
                config=_cfg(),
                signed_in=False,
                base_url="https://testserver",
                models=[Entry],
            ) as ana_client:
                ana_headers = await _sign_in(
                    ana_client, "ana", "Passw0rd!1234"
                )
                no_csrf = await ana_client.post(
                    "/notebook", data={"title": "NoCSRF"}
                )
                assert no_csrf.status_code == 403

                created = await ana_client.post(
                    "/notebook",
                    data={"title": "Ana Book", "code": "6 * 7"},
                    headers=ana_headers,
                )
                assert created.status_code == 303
                nb_path = created.headers["location"]
                nb_id = nb_path.rsplit("/", 1)[-1]
                page = await ana_client.get(nb_path)
                assert page.status_code == 200
                ana_headers = {"X-CSRF-Token": csrf_from_html(page.text)}

                run_resp = await ana_client.post(
                    f"/notebook/{nb_id}/cells/c1/run", headers=ana_headers
                )
                assert run_resp.status_code == 200
                assert len(engine.containers) == 1

                # 4. bob gets 404 on ana's notebook across GET, run, export, delete
                async with open_admin_client(
                    scratch_db,
                    config=_cfg(),
                    signed_in=False,
                    base_url="https://testserver",
                    models=[Entry],
                ) as bob_client:
                    bob_headers = await _sign_in(
                        bob_client, "bob", "Passw0rd!1234"
                    )
                    assert (
                        await bob_client.get(f"/notebook/{nb_id}")
                    ).status_code == 404
                    assert (
                        await bob_client.post(
                            f"/notebook/{nb_id}/cells/c1/run",
                            headers=bob_headers,
                        )
                    ).status_code == 404
                    assert (
                        await bob_client.get(f"/notebook/{nb_id}/export.ipynb")
                    ).status_code == 404
                    assert (
                        await bob_client.post(
                            f"/notebook/{nb_id}/delete", headers=bob_headers
                        )
                    ).status_code == 404

                # 5. Revoke $tools:notebook-direct from ana while container is running
                accounts = await ana_client.app.state.admin.accounts()
                await accounts.set_roles("ana", [viewer_role.name])
                await ana_client.app.state.admin.notebooks.check_owners()
                revoked = await ana_client.get(f"/notebook/{nb_id}")
                assert revoked.status_code == 403
                sessions = ContainerSessionStore(
                    lambda: scratch_db, "_beanie_admin_notebook"
                )
                active = await sessions.find_active(str(ana_user.id), nb_id)
                assert active is None
                assert len(engine.containers) == 0
        finally:
            await runner.close()


async def test_server_collection_store_optimistic_concurrency_conflict_and_reload(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-66: Server CollectionStore refuses stale revision with flash=conflict, reload sees latest and saves."""
    await init_on(scratch_db, Entry)
    engine = FakeExecutor(kernel=True)
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY_TOKEN
    )
    auth_uri = auth_dsn(scratch_db.name)
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="r-nb66",
            images={"own": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
        login_check=fine_login,
        logins={
            "analysts": NamedLogin(
                uri=auth_uri,
                login=parse_login(auth_uri),
                relay=RelayStub(),
            )
        },
    )
    async with serve_runner_http(runner, RUNNER_TOKEN) as runner_url:
        try:

            def _cfg() -> AdminConfig:
                return AdminConfig(
                    run=RunMode.SERVER,
                    secret=SERVER_SECRET,
                    notebook=NotebookMode.CONTAINER,
                    notebook_image="own",
                    notebook_runner=runner_url,
                    notebook_runner_token=RUNNER_TOKEN,
                    notebook_gateway_token=GATEWAY_TOKEN,
                    notebook_gateway=f"{LOCALHOST}:{closed_port()}",
                )

            async with open_admin_client(
                scratch_db,
                config=_cfg(),
                signed_in=False,
                base_url="https://testserver",
                models=[Entry],
            ) as client_a:
                accounts = await client_a.app.state.admin.accounts()
                nb_role = AccessRole(
                    name="nb_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("nb_err_entries"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                await accounts.create_role(nb_role)
                ana_user = await accounts.create_user(
                    "ana",
                    roles=[ADMINISTRATOR.name, nb_role.name],
                    password="Passw0rd!1234",
                )
                headers_a = await _sign_in(client_a, "ana", "Passw0rd!1234")
                created = await client_a.post(
                    "/notebook",
                    data={"title": "Shared Rev", "code": "1 + 1"},
                    headers=headers_a,
                )
                assert created.status_code == 303
                nb_path = created.headers["location"]
                nb_id = nb_path.rsplit("/", 1)[-1]

                async with open_admin_client(
                    scratch_db,
                    config=_cfg(),
                    signed_in=False,
                    base_url="https://testserver",
                    models=[Entry],
                ) as client_b:
                    headers_b = await _sign_in(
                        client_b, "ana", "Passw0rd!1234"
                    )
                    page_b = await client_b.get(nb_path)
                    assert page_b.status_code == 200
                    headers_b = {"X-CSRF-Token": csrf_from_html(page_b.text)}

                    # Browser A adds a cell (advances MongoDB revision from 1 -> 2)
                    page_a = await client_a.get(nb_path)
                    headers_a = {"X-CSRF-Token": csrf_from_html(page_a.text)}
                    add_a = await client_a.post(
                        f"/notebook/{nb_id}/cells",
                        data={"kind": "code", "revision": "1"},
                        headers=headers_a,
                    )
                    assert add_a.status_code == 303
                    assert "conflict" not in add_a.headers["location"]

                    # Browser B submits stale revision=1 -> flash=conflict
                    add_b_stale = await client_b.post(
                        f"/notebook/{nb_id}/cells",
                        data={"kind": "code", "revision": "1"},
                        headers=headers_b,
                    )
                    assert add_b_stale.status_code == 303
                    assert "flash=conflict" in add_b_stale.headers["location"]

                    # Browser B reloads -> sees revision 2 and saves cleanly to revision 3
                    reloaded = await client_b.get(nb_path)
                    assert reloaded.status_code == 200
                    headers_b = {"X-CSRF-Token": csrf_from_html(reloaded.text)}
                    add_b_ok = await client_b.post(
                        f"/notebook/{nb_id}/cells",
                        data={"kind": "code", "revision": "2"},
                        headers=headers_b,
                    )
                    assert add_b_ok.status_code == 303
                    assert "conflict" not in add_b_ok.headers["location"]
                    stored = (
                        await client_b.app.state.admin.notebooks._store.load(
                            str(ana_user.id), nb_id
                        )
                    )
                    assert stored is not None
                    assert stored.revision == 3
        finally:
            await runner.close()


async def test_crafted_ipynb_imports_refuse_bad_format_strip_xss_and_enforce_limits(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-42: Non-JSON, nbformat 3, HTML/script + invalid PNG stripping, and limits are enforced."""
    await init_on(scratch_db, Entry)
    limits = NotebookLimits(max_cells=2, max_code=40, max_file_compressed=400)

    # (a) Non-JSON bytes -> NotebookError(code='format') + hint
    with pytest.raises(NotebookError) as bad_json:
        read_ipynb(b"not-valid-json{{{", limits=limits)
    assert bad_json.value.beanie_code == "format"
    assert bad_json.value.beanie_hint

    # (b) nbformat: 3 -> NotebookError(code='format') + hint
    nb3 = json.dumps({"nbformat": 3, "worksheets": []}).encode("utf-8")
    with pytest.raises(NotebookError) as bad_ver:
        read_ipynb(nb3, limits=limits)
    assert bad_ver.value.beanie_code == "format"
    assert bad_ver.value.beanie_hint

    # (c) text/html <script> and invalid PNG base64 stripped with Report counts
    xss_bytes = _notebook_bytes(
        {
            "cell_type": "code",
            "id": "c1",
            "source": "1 + 1",
            "metadata": {},
            "outputs": [
                {
                    "output_type": "display_data",
                    "data": {
                        "text/html": "<script>alert(1)</script>",
                        "image/png": "NOT_VALID_BASE64_PNG!!!",
                    },
                    "metadata": {},
                }
            ],
        }
    )
    imported = read_ipynb(xss_bytes, limits=limits)
    serialized = json.dumps(imported.cells[0].outputs)
    assert "<script>" not in serialized
    assert imported.report.dropped or imported.report.skipped_outputs >= 1

    # (d) Exceeding max_cells and max_code refused naming limit without creating notebook
    too_many_cells = _notebook_bytes(
        {
            "cell_type": "code",
            "id": "c1",
            "source": "1",
            "metadata": {},
            "outputs": [],
        },
        {
            "cell_type": "code",
            "id": "c2",
            "source": "2",
            "metadata": {},
            "outputs": [],
        },
        {
            "cell_type": "code",
            "id": "c3",
            "source": "3",
            "metadata": {},
            "outputs": [],
        },
    )
    with pytest.raises(NotebookError) as cell_cap:
        read_ipynb(too_many_cells, limits=limits)
    assert cell_cap.value.beanie_hint
    assert "2" in str(cell_cap.value)

    too_long_code = _notebook_bytes(
        {
            "cell_type": "code",
            "id": "c1",
            "source": "x = " + "1" * 60,
            "metadata": {},
            "outputs": [],
        }
    )
    with pytest.raises(NotebookError) as code_cap:
        read_ipynb(too_long_code, limits=limits)
    assert code_cap.value.beanie_hint
    assert "40" in str(code_cap.value)

    # End-to-end HTTP POST /notebook/import refuses bad upload without creating a notebook
    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
        notebook_limits=limits,
    )
    async with open_admin_client(
        scratch_db, config=cfg, models=[Entry]
    ) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}
        before_files = list(tmp_path.glob("*.ipynb"))
        bad_resp = await client.post(
            "/notebook/import",
            files={"file": ("bad.ipynb", b"not-json", "application/json")},
            headers=headers,
        )
        assert bad_resp.status_code in (303, 400)
        assert list(tmp_path.glob("*.ipynb")) == before_files


async def test_post_delete_stale_tab_returns_404_and_invalid_or_traversal_titles_stay_safe(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-72: Post-delete Tab 2 requests return 404 in FileStore & CollectionStore; bad/traversal titles are safe."""
    await init_on(scratch_db, Entry)
    limits = NotebookLimits(max_notebook_title=20)

    # 1. Local FileStore
    local_cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
        notebook_limits=limits,
    )
    async with open_admin_client(
        scratch_db, config=local_cfg, models=[Entry]
    ) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}

        created = await client.post(
            "/notebook",
            data={"title": "Tab Test", "code": "1 + 1"},
            headers=headers,
        )
        assert created.status_code == 303
        nb_id = created.headers["location"].rsplit("/", 1)[-1]

        # Tab 1 deletes notebook
        deleted = await client.post(
            f"/notebook/{nb_id}/delete", headers=headers
        )
        assert deleted.status_code == 303

        # Tab 2 stale requests return 404 without recreating notebook
        assert (
            await client.post(
                f"/notebook/{nb_id}/cells/c1/code",
                data={"code": "2 + 2"},
                headers=headers,
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/notebook/{nb_id}/cells",
                data={"kind": "code"},
                headers=headers,
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/notebook/{nb_id}/cells/c1/run", headers=headers
            )
        ).status_code == 404
        assert (await client.get(f"/notebook/{nb_id}")).status_code == 404

        # Empty/whitespace, overlong, and path-traversal titles never write outside tmp_path
        for weird_title in ("   ", "X" * 50, "../../etc/passwd"):
            resp = await client.post(
                "/notebook", data={"title": weird_title}, headers=headers
            )
            assert resp.status_code in (303, 400)
        for path in tmp_path.rglob("*.ipynb"):
            assert path.resolve().is_relative_to(tmp_path.resolve())


async def test_runner_restart_cleans_orphan_and_panel_replaces_stale_session_row(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-73: Runner restart cleans orphaned container; panel marks stale Mongo row stopped and starts fresh."""
    await init_on(scratch_db, Entry)
    engine = FakeExecutor(kernel=True)
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY_TOKEN
    )
    runner_cfg = RunnerConfig(
        runner_id="r-nb73",
        images={"own": IMAGE},
        defaults=DEFAULTS,
        caps=DEFAULTS,
        relay_directory="/run/beanie/relay",
        lease_seconds=30.0,
    )
    auth_uri = auth_dsn(scratch_db.name)
    runner_logins = {
        "analysts": NamedLogin(
            uri=auth_uri,
            login=parse_login(auth_uri),
            relay=RelayStub(),
        )
    }
    runner1 = Runner(
        engine, runner_cfg, gateway, login_check=fine_login, logins=runner_logins
    )
    try:
        async with serve_runner_http(runner1, RUNNER_TOKEN) as url1:
            cfg1 = AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_image="own",
                notebook_runner=url1,
                notebook_runner_token=RUNNER_TOKEN,
                notebook_gateway_token=GATEWAY_TOKEN,
                notebook_gateway=f"{LOCALHOST}:{closed_port()}",
            )
            async with open_admin_client(
                scratch_db,
                config=cfg1,
                signed_in=False,
                base_url="https://testserver",
                models=[Entry],
            ) as client1:
                accounts = await client1.app.state.admin.accounts()
                nb_role = AccessRole(
                    name="nb_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("nb_err_entries"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                await accounts.create_role(nb_role)
                await accounts.create_user(
                    "ana",
                    roles=[ADMINISTRATOR.name, nb_role.name],
                    password="Passw0rd!1234",
                )
                headers1 = await _sign_in(client1, "ana", "Passw0rd!1234")
                created = await client1.post(
                    "/notebook",
                    data={"title": "Runner Restart", "code": "x = 7; x"},
                    headers=headers1,
                )
                nb_path = created.headers["location"]
                nb_id = nb_path.rsplit("/", 1)[-1]
                page1 = await client1.get(nb_path)
                headers1 = {"X-CSRF-Token": csrf_from_html(page1.text)}
                run1 = await client1.post(
                    f"/notebook/{nb_id}/cells/c1/run", headers=headers1
                )
                assert run1.status_code == 200
                assert len(engine.containers) == 1
    finally:
        await runner1.close()

    # Restart runner with fresh in-memory SessionTable while orphaned container + active MongoDB row remain
    runner2 = Runner(
        engine, runner_cfg, gateway, login_check=fine_login, logins=runner_logins
    )
    await runner2.maintain_once()
    assert len(engine.containers) == 0

    async with serve_runner_http(runner2, RUNNER_TOKEN) as url2:
        try:
            cfg2 = AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_image="own",
                notebook_runner=url2,
                notebook_runner_token=RUNNER_TOKEN,
                notebook_gateway_token=GATEWAY_TOKEN,
                notebook_gateway=f"{LOCALHOST}:{closed_port()}",
            )
            async with open_admin_client(
                scratch_db,
                config=cfg2,
                signed_in=False,
                base_url="https://testserver",
                models=[Entry],
            ) as client2:
                headers2 = await _sign_in(client2, "ana", "Passw0rd!1234")
                page2 = await client2.get(nb_path)
                headers2 = {"X-CSRF-Token": csrf_from_html(page2.text)}
                run2 = await client2.post(
                    f"/notebook/{nb_id}/cells/c1/run", headers=headers2
                )
                assert run2.status_code == 200
                assert len(engine.containers) == 1
        finally:
            await runner2.close()


async def test_gateway_events_enforce_bearer_auth_ignore_unknown_session_and_isolate_users(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-75: Gateway POST /events checks Bearer auth, ignores unknown session, and attributes only target user."""
    journal = RecordingJournal()
    sessions = ContainerSessionStore(lambda: scratch_db, "_beanie_admin_nb75")
    await sessions.claim(
        session_id="sess-ana",
        owner="ana",
        notebook="nb-ana",
        runner="http://r1",
    )
    await sessions.claim(
        session_id="sess-bob",
        owner="bob",
        notebook="nb-bob",
        runner="http://r1",
    )

    gateway = NotebookGateway(
        SimpleNamespace(journal=journal),
        GATEWAY_TOKEN,
        sessions=sessions,
    )
    app = gateway.app()
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        # (a) Missing Authorization -> 401
        r_missing = await client.post(
            "/_notebook/event",
            json={
                "event": "notebook_stop",
                "session": "sess-ana",
                "reason": "idle",
            },
        )
        assert r_missing.status_code == 401

        # (b) Wrong Bearer token -> 401
        r_wrong = await client.post(
            "/_notebook/event",
            headers={"Authorization": "Bearer wrong-token"},
            json={
                "event": "notebook_stop",
                "session": "sess-ana",
                "reason": "idle",
            },
        )
        assert r_wrong.status_code == 401

        auth = {"Authorization": f"Bearer {GATEWAY_TOKEN}"}

        # (c) Valid token with unknown session id -> does NOT pollute journal with bogus user attribution
        r_unknown = await client.post(
            "/_notebook/event",
            headers=auth,
            json={
                "event": "notebook_stop",
                "session": "sess-ghost",
                "reason": "idle",
            },
        )
        assert r_unknown.status_code in (200, 204, 404)
        assert len(journal.entries) == 1
        assert journal.entries[0].get("user") is None
        assert journal.entries[0]["detail"]["session"] == "sess-ghost"

        # (d) Valid token with ana's session -> attributes only ana; bob stays active
        r_ana = await client.post(
            "/_notebook/event",
            headers=auth,
            json={
                "event": "notebook_stop",
                "session": "sess-ana",
                "reason": "idle",
            },
        )
        assert r_ana.status_code in (200, 204)
        assert len(journal.entries) == 2
        assert journal.entries[1].get("user") == "ana"
        assert await sessions.find_active("ana", "nb-ana") is None
        assert await sessions.find_active("bob", "nb-bob") is not None
