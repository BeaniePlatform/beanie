"""Feature tests for container notebooks through the admin panel: runner HTTP, gateway, journal, rights, and limits."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import (
    AdminSettingsError,
    ContainerError,
    NotebookError,
)
from beanie.notebook import NotebookLimits
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import HttpPanel
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._kernel import protocol as p
from beanie.notebook._limits import LIMITS
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_container import (
    ContainerProcess,
    NotebookGateway,
    parse_gateway,
)
from beanie.platform.admin._notebook_setup import notebook_mode
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.explore._store import NOBODY
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    person_id,
    with_edit_log_in_database,
)
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import serve_runner_http
from tests.support.servers import LOCALHOST, closed_port, closed_url

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


PASSWORD = "a long password"
CSRF = {"X-CSRF-Token": csrf_token(KEY)}
SECRET = "s" * 40
GATEWAY = "g" * 40
IMAGE = "registry.example/beanie-notebook@sha256:" + "a" * 64
BEARER = {"Authorization": f"Bearer {GATEWAY}", "Cookie": ""}


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


class LatePanel:
    """Runner callback forwarding events to the panel gateway once created."""

    def __init__(self, world: SimpleNamespace) -> None:
        self.world = world

    async def event(self, event: dict[str, Any]) -> None:
        if self.world.gateway is not None:
            await self.world.gateway.event(event)


def _local_config(runner_url: str, **changes: Any) -> AdminConfig:
    values: dict[str, Any] = {
        "key": KEY,
        "notebook": NotebookMode.CONTAINER,
        "notebook_image": "own",
        "notebook_runner": runner_url,
        "notebook_runner_token": SECRET,
        "notebook_gateway_token": GATEWAY,
        "notebook_gateway": f"{LOCALHOST}:{closed_port()}",
    }
    return AdminConfig(**{**values, **changes})


def _server_config(runner_url: str, **changes: Any) -> AdminConfig:
    values: dict[str, Any] = {
        "run": RunMode.SERVER,
        "secret": SERVER_SECRET,
        "secure_cookies": False,
        "notebook": NotebookMode.CONTAINER,
        "notebook_image": "own",
        "notebook_runner": runner_url,
        "notebook_runner_token": SECRET,
        "notebook_gateway_token": GATEWAY,
        "notebook_gateway": f"{LOCALHOST}:{closed_port()}",
    }
    return AdminConfig(**{**values, **changes})


@pytest.fixture
async def world() -> AsyncIterator[SimpleNamespace]:
    made = SimpleNamespace(
        runner=None,
        executor=FakeExecutor(kernel=True),
        gateway=None,
        url="",
    )
    made.runner = Runner(
        made.executor,
        RunnerConfig(runner_id="t", images={"default": IMAGE, "own": IMAGE}),
        LatePanel(made),
        start_timeout=3,
        cancel_grace=0.3,
    )
    async with serve_runner_http(made.runner, SECRET) as url:
        made.url = url
        yield made
    await made.runner.close()


@pytest.fixture
async def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    await init_on(scratch_db, Pet)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Pet],
    }


@pytest.fixture
async def panel(
    world: SimpleNamespace,
    make_client: Callable[..., Any],
    options: dict[str, Any],
) -> AdminClient:
    client: AdminClient = await make_client(
        _local_config(world.url), **options
    )
    world.gateway = client.app.state.admin.notebook_gateway
    return client


@pytest.fixture
async def gw(
    world: SimpleNamespace, panel: AdminClient
) -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=world.gateway.app()),
        base_url="http://gateway",
    ) as client:
        yield client


async def _new_notebook(client: AdminClient) -> str:
    response = await client.post("/notebook", headers=CSRF)
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[1]


async def _run_code(
    client: AdminClient, notebook: str, code: str, cell: str = "c1"
) -> httpx2.Response:
    return await client.post(
        f"/notebook/{notebook}/cells/{cell}/run",
        data={"code": code},
        headers=CSRF,
    )


async def _sign_in_person(first: AdminClient, name: str) -> httpx2.AsyncClient:
    client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=first.app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    )
    done = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert done.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


# -- notebook mode settings ---------------------------------------------------


@pytest.mark.parametrize(
    "value, run, expected",
    [
        (None, RunMode.LOCAL, NotebookMode.LOCAL),
        (None, RunMode.SERVER, NotebookMode.OFF),
        (None, RunMode.EMBEDDED, NotebookMode.OFF),
        (NotebookMode.OFF, RunMode.LOCAL, NotebookMode.OFF),
        (NotebookMode.LOCAL, RunMode.SERVER, NotebookMode.LOCAL),
        (NotebookMode.CONTAINER, RunMode.SERVER, NotebookMode.CONTAINER),
    ],
)
def test_the_notebook_mode_follows_the_setting_and_the_run_mode(
    value: NotebookMode | None, run: RunMode, expected: NotebookMode
) -> None:
    assert notebook_mode(AdminConfig(key=KEY, notebook=value), run) is expected


def test_a_wrong_mode_word_is_refused_by_pydantic() -> None:
    from pydantic import ValidationError

    bad: Any = "docker"
    with pytest.raises(ValidationError, match="notebook"):
        AdminConfig(key=KEY, notebook=bad)


async def test_the_container_mode_needs_the_runner_and_its_token(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    for config in (
        AdminConfig(key=KEY, notebook=NotebookMode.CONTAINER),
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.CONTAINER,
            notebook_runner="http://r",
        ),
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.CONTAINER,
            notebook_image="own",
            notebook_runner_token=SECRET,
            notebook_gateway_token=GATEWAY,
        ),
    ):
        with pytest.raises(AdminSettingsError) as raised:
            await make_client(config, **options)
        assert "notebook-runner" in str(raised.value)
        assert raised.value.beanie_hint


async def test_the_container_mode_needs_both_tokens(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    for config in (
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.CONTAINER,
            notebook_image="own",
            notebook_runner="http://r",
            notebook_runner_token=SECRET,
        ),
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.CONTAINER,
            notebook_image="own",
            notebook_runner="http://r",
            notebook_gateway_token=GATEWAY,
        ),
    ):
        with pytest.raises(AdminSettingsError) as raised:
            await make_client(config, **options)
        assert "notebook_gateway_token" in str(raised.value)
        assert raised.value.beanie_hint


async def test_a_short_token_or_the_same_token_twice_is_refused(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    short = AdminConfig(
        key=KEY,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner="http://r",
        notebook_runner_token="short",
        notebook_gateway_token=GATEWAY,
    )
    with pytest.raises(AdminSettingsError) as raised:
        await make_client(short, **options)
    assert "too short" in str(raised.value)
    assert raised.value.beanie_hint
    same = AdminConfig(
        key=KEY,
        notebook=NotebookMode.CONTAINER,
        notebook_image="own",
        notebook_runner="http://r",
        notebook_runner_token=SECRET,
        notebook_gateway_token=SECRET,
    )
    with pytest.raises(AdminSettingsError) as raised:
        await make_client(same, **options)
    assert "must differ" in str(raised.value)
    assert raised.value.beanie_hint


# -- pages and cells ----------------------------------------------------------


async def test_the_page_says_the_code_runs_in_a_container(
    panel: AdminClient,
) -> None:
    notebook = await _new_notebook(panel)
    page = await panel.get(f"/notebook/{notebook}")
    assert page.status_code == 200
    assert "Your code runs in a container" in page.text
    assert "code execution with the rights of the panel" not in page.text


async def test_a_cell_runs_in_a_container_and_shows_its_output(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    assert world.executor.containers == {}
    ran = await _run_code(panel, notebook, "6 * 7")
    assert ran.status_code == 200
    assert "6 * 7" in ran.text
    assert len(world.executor.containers) == 1
    spec = world.executor.specs[0]
    assert spec.network == "none"
    assert spec.labels["beanie.session"]


async def test_a_second_cell_uses_the_same_container(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "a = 1")
    await _run_code(panel, notebook, "a", cell="c1")
    assert len(world.executor.containers) == 1


async def test_restart_and_delete_remove_the_container(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    first = next(iter(world.executor.containers))
    restarted = await panel.post(f"/notebook/{notebook}/restart", headers=CSRF)
    assert restarted.status_code in (200, 303)
    assert first not in world.executor.containers
    await _run_code(panel, notebook, "2")
    assert len(world.executor.containers) == 1
    await panel.post(f"/notebook/{notebook}/delete", headers=CSRF)
    assert world.executor.containers == {}


async def test_a_cell_that_takes_too_long_ends_the_container(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    kernel = next(iter(world.executor.kernels.values()))
    kernel.program = lambda k, m: None
    panel.app.state.admin.notebooks._timeout = 0.4
    book = panel.app.state.admin.notebooks.of(None)[0]
    book._timeout = 0.4
    ran = await _run_code(panel, notebook, "while True: pass")
    assert "longer than" in ran.text
    assert world.executor.containers == {}


async def test_local_container_cancel_uses_nobody_wire_owner(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    book = panel.app.state.admin.notebooks.of(None)[0]
    assert book.owner is None
    (session,) = [s["session"] for s in world.runner.sessions_of(NOBODY)]
    assert session == book.process.session
    await book.process.send({"op": "cancel"})
    with pytest.raises(ContainerError):
        await world.runner.cancel(session, "local")


async def test_a_runner_that_is_gone_is_explained_on_the_cell(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(closed_url()), **options)
    notebook = await _new_notebook(client)
    ran = await _run_code(client, notebook, "1")
    assert ran.status_code == 200
    assert "does not answer" in ran.text
    assert "notebook-runner" in ran.text


# -- gateway and token isolation ----------------------------------------------


async def test_the_gateway_takes_events_only_with_the_token_and_no_login(
    panel: AdminClient, gw: httpx2.AsyncClient
) -> None:
    no_cookie = {"Cookie": ""}
    body = {"event": "notebook_stop", "session": "x", "reason": "idle"}
    refused = await gw.post("/_notebook/event", json=body, headers=no_cookie)
    assert refused.status_code == 401
    wrong = await gw.post(
        "/_notebook/event",
        json=body,
        headers={**no_cookie, "Authorization": "Bearer wrong"},
    )
    assert wrong.status_code == 401
    right = await gw.post("/_notebook/event", json=body, headers=BEARER)
    assert right.status_code == 204
    bad = await gw.post(
        "/_notebook/event", content=b"not json", headers=BEARER
    )
    assert bad.status_code == 400


async def test_the_gateway_has_no_data_route_any_more(
    panel: AdminClient, gw: httpx2.AsyncClient
) -> None:
    right = await gw.post(
        "/_notebook/data",
        json={"session": "x", "method": "data.count", "params": {}},
        headers=BEARER,
    )
    assert right.status_code == 404


async def test_the_runner_token_does_not_open_the_gateway(
    panel: AdminClient, gw: httpx2.AsyncClient
) -> None:
    body = {"event": "notebook_stop", "session": "x", "reason": "idle"}
    wrong = await gw.post(
        "/_notebook/event",
        json=body,
        headers={"Authorization": f"Bearer {SECRET}", "Cookie": ""},
    )
    assert wrong.status_code == 401
    right = await gw.post("/_notebook/event", json=body, headers=BEARER)
    assert right.status_code == 204


async def test_the_gateway_token_does_not_open_the_runner(
    world: SimpleNamespace, panel: AdminClient
) -> None:
    async with httpx2.AsyncClient(base_url=world.url) as http:
        response = await http.get(
            "/health", headers={"Authorization": f"Bearer {GATEWAY}"}
        )
    assert response.status_code == 401


async def test_the_public_panel_does_not_know_the_gateway_routes(
    panel: AdminClient,
) -> None:
    body = {"session": "x", "method": "data.count", "params": {}}
    for path in ("/_notebook/data", "/_notebook/event"):
        unauth = await panel.post(path, json=body, headers=dict(BEARER))
        assert unauth.status_code == 401, path
        signed = await panel.post(path, json=body, headers=CSRF)
        assert signed.status_code == 404, path
    assert all(
        "_notebook" not in getattr(route, "path", "")
        for route in panel.app.routes
    )


async def test_a_bad_event_body_is_a_400(
    panel: AdminClient, gw: httpx2.AsyncClient
) -> None:
    for content in (b"not json", b"[1]"):
        got = await gw.post(
            "/_notebook/event", content=content, headers=BEARER
        )
        assert got.status_code == 400


@pytest.mark.slow
async def test_the_right_token_always_passes_and_only_wrong_ones_are_slowed(
    gw: httpx2.AsyncClient,
) -> None:
    body = {"event": "notebook_stop", "session": "x", "reason": "idle"}
    for _ in range(25):
        got = await gw.post(
            "/_notebook/event",
            json=body,
            headers={"Authorization": "Bearer wrong"},
        )
        assert got.status_code == 401
    right = await gw.post("/_notebook/event", json=body, headers=BEARER)
    assert right.status_code == 204


def test_the_gateway_address_is_loopback_or_a_socket(tmp_path: Path) -> None:
    port = closed_port()
    localhost_name = "localhost"
    ipv6_loopback = "[::1]"
    any_host = "0.0.0.0"
    private_host = "10.0.0.5"
    assert parse_gateway(f"{LOCALHOST}:{port}") == (LOCALHOST, port, None)
    assert parse_gateway(f"{localhost_name}:{port}") == (LOCALHOST, port, None)
    assert parse_gateway(f"{ipv6_loopback}:{port}") == ("::1", port, None)
    sock = str(tmp_path / "gateway.sock")
    assert parse_gateway(f"unix:{sock}") == (None, None, sock)
    for bad in (
        f"{any_host}:{port}",
        f"{private_host}:{port}",
        "example.com:80",
        str(port),
        f"{LOCALHOST}:x",
        "unix:",
    ):
        with pytest.raises(AdminSettingsError) as bad_err:
            parse_gateway(bad)
        assert "notebook_gateway" in str(bad_err.value)
        assert bad_err.value.beanie_hint


async def test_a_configured_gateway_address_that_is_not_local_stops_the_panel(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    port = closed_port()
    any_host = "0.0.0.0"
    config = _local_config("http://r", notebook_gateway=f"{any_host}:{port}")
    with pytest.raises(AdminSettingsError) as raised:
        await make_client(config, **options)
    assert "this machine" in str(raised.value)
    assert raised.value.beanie_hint


async def test_a_real_listener_answers_the_runner_over_http(
    world: SimpleNamespace,
    make_client: Callable[..., Any],
    options: dict[str, Any],
) -> None:
    port = closed_port()
    config = _local_config(world.url, notebook_gateway=f"{LOCALHOST}:{port}")
    client = await make_client(config, **options)
    world.gateway = client.app.state.admin.notebook_gateway
    panel_side = HttpPanel(f"http://{LOCALHOST}:{port}", GATEWAY)
    wrong = HttpPanel(f"http://{LOCALHOST}:{port}", "w" * 40)
    try:
        await panel_side.event(
            {"event": "notebook_stop", "session": "x", "reason": "idle"}
        )
        with pytest.raises(ContainerError) as denied:
            await wrong.event({"event": "notebook_stop", "session": "x"})
        assert "401" in str(denied.value) or "not allowed" in str(denied.value)
        assert denied.value.beanie_hint
    finally:
        await panel_side.aclose()
        await wrong.aclose()


@pytest.mark.skipif(sys.platform == "win32", reason="folder modes are POSIX")
def test_a_gateway_socket_in_a_folder_others_can_enter_is_refused(
    tmp_path: Path,
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    with pytest.raises(AdminSettingsError) as raised:
        parse_gateway(f"unix:{shared}/gateway.sock")
    assert "private folder" in str(raised.value)
    assert raised.value.beanie_hint
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    resolved = parse_gateway(f"unix:{private}/gateway.sock")[2]
    assert resolved is not None
    assert resolved.endswith("gateway.sock")


# -- journaling ---------------------------------------------------------------


async def test_the_start_run_and_stop_of_a_container_are_in_the_edit_log(
    panel: AdminClient,
    world: SimpleNamespace,
    scratch_db: AsyncDatabase[Any],
) -> None:
    notebook = await _new_notebook(panel)
    code = "secret_value = 'hunter2-in-code'\n6 * 7"
    await _run_code(panel, notebook, code)
    await panel.post(f"/notebook/{notebook}/delete", headers=CSRF)
    await asyncio.sleep(0.3)
    entries = [
        e
        async for e in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False}
        )
    ]
    actions = [e["action"] for e in entries]
    assert "notebook.start" in actions
    assert "notebook.stop" in actions
    assert "notebook.run" in actions
    run_entry = next(e for e in entries if e["action"] == "notebook.run")
    assert (
        run_entry["detail"]["sha256"]
        == hashlib.sha256(code.encode()).hexdigest()
    )
    assert run_entry["detail"]["chars"] == len(code)
    assert "hunter2-in-code" not in repr(run_entry)
    stop = next(e for e in entries if e["action"] == "notebook.stop")
    assert stop["detail"]["reason"] == "stop"


async def test_the_runner_cannot_forge_the_journal(
    panel: AdminClient,
    gw: httpx2.AsyncClient,
    world: SimpleNamespace,
    scratch_db: AsyncDatabase[Any],
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    (session,) = [s["session"] for s in world.runner.sessions_of(NOBODY)]
    forged = await gw.post(
        "/_notebook/event",
        json={"event": "edit_update", "session": session, "person": "root"},
        headers=BEARER,
    )
    assert forged.status_code == 400
    ok = await gw.post(
        "/_notebook/event",
        json={
            "event": "notebook_stop",
            "session": session,
            "person": "root",
            "reason": "idle",
        },
        headers=BEARER,
    )
    assert ok.status_code == 204
    none = await gw.post(
        "/_notebook/event",
        json={"event": "notebook_stop", "session": "nope", "person": "root"},
        headers=BEARER,
    )
    assert none.status_code == 204
    entries = [
        e
        async for e in scratch_db[journal_collection("_beanie_admin")].find(
            {"action": "notebook.stop"}
        )
    ]
    assert [e["user"] for e in entries] == [None, None]
    assert entries[0]["detail"]["reason"] == "idle"
    assert entries[1]["detail"]["session"] == "nope"
    assert "earlier run" in entries[1]["detail"]["note"]


async def test_the_refusal_of_the_edit_log_names_the_hint_to_the_person(
    panel: AdminClient,
    world: SimpleNamespace,
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    notebook = await _new_notebook(panel)
    await panel.get("/")
    await refuse_edit_log("notebook.start")
    ran = await _run_code(panel, notebook, "1")
    assert ran.status_code == 200
    assert "so the notebook was not started" in ran.text
    assert "needs the right to write the collection" in ran.text
    assert world.executor.containers == {}


# -- server mode rights and sign-out -----------------------------------------


@pytest.fixture
async def server_world(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    options: dict[str, Any],
) -> AsyncIterator[tuple[AdminClient, SimpleNamespace]]:
    from beanie._rights import Right
    from beanie.notebook._container.login import Login
    from beanie.notebook._container.runner import NamedLogin
    from beanie.platform.access import AccessRole, Collections

    async def _accept_login(_uri: str) -> str | None:
        await asyncio.sleep(0)
        return None

    made = SimpleNamespace(
        runner=None,
        executor=FakeExecutor(kernel=True),
        gateway=None,
        url="",
    )
    made.runner = Runner(
        made.executor,
        RunnerConfig(runner_id="t", images={"default": IMAGE, "own": IMAGE}),
        LatePanel(made),
        login_check=_accept_login,
        logins={
            "analysts": NamedLogin(
                uri=server_dsn(),
                login=Login(hosts=((LOCALHOST, 1),), database=scratch_db.name),
                relay=None,
            )
        },
        start_timeout=3,
        cancel_grace=0.3,
    )
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    viewer2 = AccessRole(
        name="viewer2",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    analyst = AccessRole(
        name="analyst",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
        notebook_login="analysts",
    )
    manager = AccessRole(
        name="manager",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.MANAGE_USERS,
        },
    )
    await accounts.create_role(viewer2)
    await accounts.create_role(analyst)
    await accounts.create_role(manager)
    await accounts.create_user("root", [manager.name], password=PASSWORD)
    await accounts.create_user("vic", [viewer2.name], password=PASSWORD)
    await accounts.create_user("ana", [analyst.name], password=PASSWORD)
    await accounts.create_user("bob", [analyst.name], password=PASSWORD)
    async with serve_runner_http(made.runner, SECRET) as url:
        made.url = url
        first: AdminClient = await make_client(
            _server_config(made.url), signed_in=False, **options
        )
        made.gateway = first.app.state.admin.notebook_gateway
        yield first, made
    await made.runner.close()


async def test_an_analyst_may_open_a_notebook_and_a_plain_viewer_may_not(
    server_world: tuple[AdminClient, SimpleNamespace],
) -> None:
    first, _ = server_world
    analyst = await _sign_in_person(first, "ana")
    viewer = await _sign_in_person(first, "vic")
    admin = await _sign_in_person(first, "root")
    try:
        got = await analyst.post("/notebook")
        assert got.status_code == 303
        assert (await admin.post("/notebook")).status_code == 403
        assert 'href="/notebook"' not in (await admin.get("/")).text
        refused = await viewer.post("/notebook")
        assert refused.status_code == 403
        assert "does not hold the right" in refused.text
        assert 'href="/notebook"' in (await analyst.get("/")).text
        assert 'href="/notebook"' not in (await viewer.get("/")).text
    finally:
        for client in (analyst, viewer, admin):
            await client.aclose()


async def test_an_analyst_runs_a_cell_with_the_rights_of_the_role(
    server_world: tuple[AdminClient, SimpleNamespace],
    scratch_db: AsyncDatabase[Any],
) -> None:
    first, world = server_world
    await scratch_db["pets"].insert_one({"name": "Rex", "legs": 4})
    analyst = await _sign_in_person(first, "ana")
    try:
        made = await analyst.post("/notebook")
        notebook = made.headers["location"].rsplit("/", 1)[1]
        ran = await analyst.post(
            f"/notebook/{notebook}/cells/c1/run", data={"code": "1 + 1"}
        )
        assert ran.status_code == 200
        assert "1 + 1" in ran.text
        spec = world.executor.specs[0]
        assert spec.network == "none"
    finally:
        await analyst.aclose()


async def test_a_notebook_belongs_to_its_owner_in_a_container_too(
    server_world: tuple[AdminClient, SimpleNamespace],
) -> None:
    first, _ = server_world
    analyst = await _sign_in_person(first, "ana")
    other = await _sign_in_person(first, "bob")
    try:
        made = await analyst.post("/notebook")
        notebook = made.headers["location"].rsplit("/", 1)[1]
        assert (await other.get(f"/notebook/{notebook}")).status_code == 404
    finally:
        await analyst.aclose()
        await other.aclose()


async def test_signing_out_ends_the_containers_of_that_person(
    server_world: tuple[AdminClient, SimpleNamespace],
) -> None:
    first, world = server_world
    ana = await _sign_in_person(first, "ana")
    bob = await _sign_in_person(first, "bob")
    try:
        for client in (ana, bob):
            made = await client.post("/notebook")
            notebook = made.headers["location"].rsplit("/", 1)[1]
            await client.post(
                f"/notebook/{notebook}/cells/c1/run", data={"code": "1"}
            )
        assert len(world.executor.containers) == 2
        await ana.post("/logout")
        assert len(world.executor.containers) == 1
        bob_id = await person_id(first, "bob")
        ana_id = await person_id(first, "ana")
        assert [s["session"] for s in world.runner.sessions_of(bob_id)] != []
        assert world.runner.sessions_of(ana_id) == []
    finally:
        await ana.aclose()
        await bob.aclose()


# -- runner state on notebooks page ------------------------------------------


async def test_the_page_lists_the_containers_of_the_person(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    page = await panel.get("/notebook?flash=restarted")
    assert page.status_code == 200
    assert "The notebook runner answers" in page.text
    assert "a cell runs" not in page.text
    assert "min idle" in page.text
    assert "Containers" in page.text
    assert "nb.find" not in page.text
    assert "<code>db</code>" not in page.text


async def test_the_page_says_when_no_container_runs(
    panel: AdminClient,
) -> None:
    await _new_notebook(panel)
    page = await panel.get("/notebook?flash=restarted")
    assert "No container is running" in page.text


async def test_the_page_says_when_the_runner_does_not_answer(
    make_client: Callable[..., Any], options: dict[str, Any]
) -> None:
    client = await make_client(_local_config(closed_url()), **options)
    await _new_notebook(client)
    page = await client.get("/notebook?flash=restarted")
    assert page.status_code == 200
    assert "does not answer" in page.text
    assert "beanie notebook-runner" in page.text


async def test_the_page_says_why_the_models_could_not_be_built(
    panel: AdminClient, world: SimpleNamespace
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    kernel = next(iter(world.executor.kernels.values()))
    kernel.say(
        p.notification(
            "session.error", {"text": "Order.total: type Money is not plain"}
        )
    )
    for _ in range(100):
        if not world.runner.table.sessions():
            break
        await asyncio.sleep(0.05)
    page = await panel.get("/notebook?flash=restarted")
    assert "Order.total: type Money is not plain" in page.text
    assert "your own image" in page.text


# -- limits, stop while starting, runner ownership, import ownership ---------


async def test_a_container_panel_obeys_the_notebook_limits_of_its_config(
    world: SimpleNamespace,
    make_client: Callable[..., Any],
    options: dict[str, Any],
) -> None:
    config = _local_config(
        world.url, notebook_limits=NotebookLimits(max_notebooks=1)
    )
    client = await make_client(config, **options)
    await _new_notebook(client)
    again = await client.post("/notebook", headers=CSRF)
    assert "flash=notebooks" in again.headers["location"]


async def test_the_output_of_a_container_is_cut_at_the_limits_of_its_config() -> (
    None
):
    class FixedClient:
        async def start(self, *args: Any, **kwargs: Any) -> dict[str, str]:
            await asyncio.sleep(0)
            return {"session": "s1"}

        async def run(
            self,
            session: str,
            owner: str,
            cell_id: str,
            code: str,
            timeout: float,
        ) -> dict[str, Any]:
            await asyncio.sleep(0)
            return {
                "status": "error",
                "outputs": [{"type": "text", "text": "x" * 50}],
                "error": {"name": "E", "message": "m" * 50, "trace": ""},
            }

    class StubGateway:
        async def find_session(
            self, owner: str | None, notebook: str
        ) -> str | None:
            await asyncio.sleep(0)
            return None

        async def claim_session(
            self,
            session: str,
            owner: str | None,
            notebook: str,
            *,
            runner: str = "",
        ) -> None:
            await asyncio.sleep(0)

        def track_local(self, session: str, process: Any) -> None:
            return None

        async def journal_start(self, owner: str, notebook: str) -> None:
            await asyncio.sleep(0)

        async def journal_finish(
            self, entry: Any, *, ok: bool, error: str | None = None
        ) -> None:
            await asyncio.sleep(0)

    small = NotebookLimits(max_text=10, max_error_message=7)
    process = ContainerProcess(
        "ana", FixedClient(), StubGateway(), limits=small
    )
    await process.start()
    result = await process.run("c1", "1", 5)
    assert result.outputs[0]["text"].startswith(
        "x" * 10 + "\n[text shown 10 of 50"
    )
    assert result.error is not None
    assert result.error["message"].startswith(
        "m" * 7 + "\n[text shown 7 of 50"
    )


async def test_the_reason_of_a_stop_is_cut_at_the_limit_of_its_config(
    world: SimpleNamespace,
    make_client: Callable[..., Any],
    options: dict[str, Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    config = _local_config(
        world.url, notebook_limits=NotebookLimits(max_reason=4)
    )
    client = await make_client(config, **options)
    world.gateway = client.app.state.admin.notebook_gateway
    notebook = await _new_notebook(client)
    await _run_code(client, notebook, "1")
    (session,) = [s["session"] for s in world.runner.sessions_of(NOBODY)]
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=world.gateway.app()),
        base_url="http://gateway",
    ) as gateway:
        done = await gateway.post(
            "/_notebook/event",
            json={
                "event": "notebook_stop",
                "session": session,
                "reason": "idle for a long time",
            },
            headers=BEARER,
        )
    assert done.status_code == 204
    entry = await scratch_db[journal_collection("_beanie_admin")].find_one(
        {"action": "notebook.stop"}
    )
    assert entry is not None
    assert entry["detail"]["reason"] == "idle [cut, 20 characters]"


async def test_the_reason_of_a_stop_is_cut_at_the_limit_of_the_model(
    panel: AdminClient,
    gw: httpx2.AsyncClient,
    world: SimpleNamespace,
    scratch_db: AsyncDatabase[Any],
) -> None:
    notebook = await _new_notebook(panel)
    await _run_code(panel, notebook, "1")
    (session,) = [s["session"] for s in world.runner.sessions_of(NOBODY)]
    reason = "r" * (LIMITS.max_reason + 30)
    sent = await gw.post(
        "/_notebook/event",
        json={"event": "notebook_stop", "session": session, "reason": reason},
        headers=BEARER,
    )
    assert sent.status_code == 204
    entries = [
        e
        async for e in scratch_db[journal_collection("_beanie_admin")].find(
            {"action": "notebook.stop"}
        )
    ]
    assert entries[0]["detail"]["reason"] == (
        "r" * LIMITS.max_reason + f" [cut, {len(reason)} characters]"
    )


async def test_a_stop_while_the_container_is_starting_ends_it_when_it_is_up() -> (
    None
):
    release = asyncio.Event()
    stopped: list[tuple[str, str]] = []

    class SlowStartClient:
        async def start(
            self, owner: str, notebook: str, **kw: Any
        ) -> dict[str, str]:
            await release.wait()
            return {"session": "s1"}

        async def stop(
            self, session: str, owner: str, reason: str = "stop"
        ) -> None:
            stopped.append((session, reason))

    class StubGateway:
        async def find_session(
            self, owner: str | None, notebook: str
        ) -> str | None:
            await asyncio.sleep(0)
            return None

        async def claim_session(
            self,
            session: str,
            owner: str | None,
            notebook: str,
            *,
            runner: str = "",
        ) -> None:
            await asyncio.sleep(0)

        async def mark_stopped(self, session: str) -> None:
            await asyncio.sleep(0)

        def track_local(self, session: str, process: Any) -> None:
            return None

        async def journal_start(self, owner: str, notebook: str) -> None:
            await asyncio.sleep(0)

        async def journal_finish(
            self, entry: Any, *, ok: bool, error: str | None = None
        ) -> None:
            await asyncio.sleep(0)

    process = ContainerProcess("ana", SlowStartClient(), StubGateway())
    starting = asyncio.create_task(process.start())
    await asyncio.sleep(0.05)
    await process.kill()
    release.set()
    with pytest.raises(NotebookError) as stopped_err:
        await starting
    assert "stopped" in str(stopped_err.value)
    assert stopped_err.value.beanie_hint
    assert stopped == [("s1", "stop")]
    assert process.alive is False


async def test_an_imported_notebook_belongs_to_the_person_who_imported_it(
    server_world: tuple[AdminClient, SimpleNamespace],
) -> None:
    first, _ = server_world
    ana = await _sign_in_person(first, "ana")
    bob = await _sign_in_person(first, "bob")
    try:
        file = json.dumps(
            {
                "nbformat": 4,
                "nbformat_minor": 5,
                "metadata": {"beanie": {"title": "Ana's sales"}},
                "cells": [
                    {
                        "cell_type": "code",
                        "id": "a",
                        "execution_count": None,
                        "metadata": {},
                        "source": "total = 6 * 7",
                        "outputs": [],
                    }
                ],
            }
        ).encode()
        sent = await ana.post(
            "/notebook/import",
            files={"file": ("sales.ipynb", file, "application/json")},
        )
        assert sent.status_code == 303
        mine = sent.headers["location"].split("?")[0]
        assert "Ana" in (await ana.get("/notebook")).text
        assert "total = 6 * 7" in (await ana.get(mine)).text
        assert "Ana" not in (await bob.get("/notebook")).text
        assert (await bob.get(mine)).status_code == 404
    finally:
        await ana.aclose()
        await bob.aclose()


async def test_gateway_backoff_grows_on_wrong_tokens_via_wait_seam() -> None:
    waits: list[float] = []

    async def record_wait(seconds: float) -> None:
        await asyncio.sleep(0)
        waits.append(seconds)

    gateway = NotebookGateway(
        SimpleNamespace(journal=None), GATEWAY, wait=record_wait
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=gateway.app()),
        base_url="http://gw",
    ) as client:
        for _ in range(3):
            reply = await client.post(
                "/_notebook/event",
                json={"event": "notebook_stop", "session": "s1"},
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert reply.status_code == 401
            assert reply.json() == {
                "error": {"code": -32001, "message": "not allowed"}
            }
        assert waits == [
            pytest.approx(0.05),
            pytest.approx(0.10),
            pytest.approx(0.15),
        ]

        for _ in range(39):
            reply = await client.post(
                "/_notebook/event",
                json={"event": "notebook_stop", "session": "s1"},
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert reply.status_code == 401
        assert len(waits) == 42
        assert waits[-3:] == [
            pytest.approx(2.0),
            pytest.approx(2.0),
            pytest.approx(2.0),
        ]

        allowed = await client.post(
            "/_notebook/event",
            json={"event": "notebook_stop", "session": "unknown"},
            headers=BEARER,
        )
        assert allowed.status_code == 204
        assert len(waits) == 42
