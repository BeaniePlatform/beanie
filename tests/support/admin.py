"""Shared test helpers for beanie.platform.admin HTTP/ASGI and CLI tests (helpers only, never models)."""

from __future__ import annotations

import asyncio
import html as html_lib
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from http.cookies import Morsel, SimpleCookie
from pathlib import Path
from typing import Any

import httpx2
from asgi_lifespan import LifespanManager
from click.testing import CliRunner, Result
from fastapi import FastAPI
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.executors.cli import cli
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._panel_sessions import PANEL_COOKIE
from beanie.platform.admin._security import COOKIE, cookie_name
from beanie.platform.admin._sessions import SESSION_COOKIE
from tests.support.database import server_dsn, unique_database_name
from tests.support.failpoint import unique_app_name
from tests.support.servers import LOCALHOST

KEY = "k" * 32
EMBEDDED_SECRET = "e" * 40
SERVER_SECRET = "s" * 40
OWNER = "owner"
EMBEDDED_TOKEN = {"X-CSRF-Token": "session-of-the-client"}


LOCAL_COOKIE = cookie_name(COOKIE, "0")  # the test transport has no port
UNIT_TAG = "unit"  # the tag of an auth a unit test builds by hand
UNIT_SESSION_COOKIE = cookie_name(SESSION_COOKIE, UNIT_TAG)
UNIT_PANEL_COOKIE = cookie_name(PANEL_COOKIE, UNIT_TAG)


def session_cookie_of(app: FastAPI) -> str:
    """The plain name of the session cookie of a server panel."""
    return cookie_name(SESSION_COOKIE, app.state.admin.cookie_tag())


def panel_cookie_of(app: FastAPI) -> str:
    """The name of the session cookie of an embedded panel."""
    return cookie_name(PANEL_COOKIE, app.state.admin.cookie_tag())


class AdminClient(httpx2.AsyncClient):
    """Async HTTP client bound to a Beanie admin ASGI app."""

    app: FastAPI


async def person_id(client: AdminClient, name: str) -> str:
    """The id of a person of a server panel: the key the panel keeps their
    things under (their name can change, their id cannot)."""
    accounts = await client.app.state.admin.accounts()
    return str((await accounts.get_user(name)).id)


class SessionClient(AdminClient):
    """Client that substitutes the session CSRF token where a test passes EMBEDDED_TOKEN."""

    _csrf: str | None = None

    async def send(
        self, request: httpx2.Request, **options: Any
    ) -> httpx2.Response:
        if (
            request.headers.get("x-csrf-token")
            == EMBEDDED_TOKEN["X-CSRF-Token"]
        ):
            csrf = self._csrf
            if csrf is None:
                page = await self.get("/")
                found = re.search(
                    r'name="csrf-token" content="([^"]*)"', page.text
                )
                assert found, page.text[:200]
                csrf = found.group(1)
                self._csrf = csrf
                self.cookies.set_cookie_header(request)
            request.headers["x-csrf-token"] = csrf
        return await super().send(request, **options)


def csrf_from_html(html: str) -> str:
    """Extract the CSRF meta token from a rendered admin HTML page."""
    found = re.search(r'name="csrf-token" content="([^"]*)"', html)
    assert found, html[:300]
    return found.group(1)


def cookie_from_response(
    response: httpx2.Response, name: str
) -> tuple[Morsel[str] | None, str | None]:
    """Return the parsed cookie morsel and raw Set-Cookie header line for `name`."""
    for line in response.headers.get_list("set-cookie"):
        jar: SimpleCookie = SimpleCookie()
        jar.load(line)
        if name in jar:
            return jar[name], line
    return None, None


def invoke_admin(*args: str, env: Mapping[str, str] | None = None) -> Result:
    """Invoke `beanie admin ...` through Click's CliRunner."""
    return CliRunner().invoke(cli, ["admin", *args], env=dict(env or {}))


def write_admin_config(
    tmp_path: Path, text: str, name: str = "beanie.toml"
) -> str:
    """Write a TOML config file under `tmp_path` and return its string path."""
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


@asynccontextmanager
async def open_admin_client(
    db: AsyncDatabase[Any] | None = None,
    config: AdminConfig | None = None,
    *,
    signed_in: bool = True,
    host: str = LOCALHOST,
    base_url: str = "http://testserver",
    follow_redirects: bool = False,
    **options: Any,
) -> AsyncIterator[AdminClient]:
    """Start an admin ASGI app with LifespanManager and yield a bound client."""
    cfg = config or AdminConfig(key=KEY)
    app = create_admin_app(cfg, database=db, **options)
    headers = {"Host": host}
    if signed_in and cfg.key:
        headers["Cookie"] = f"{LOCAL_COOKIE}={cfg.key}"
    async with (
        LifespanManager(app),
        AdminClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=base_url,
            headers=headers,
            follow_redirects=follow_redirects,
        ) as client,
    ):
        client.app = app
        yield client


@asynccontextmanager
async def open_embedded_client(
    db: AsyncDatabase[Any],
    *,
    config: AdminConfig | None = None,
    config_options: Mapping[str, Any] | None = None,
    person: Principal | None = None,
    auth: Callable[[Any], Any] | None = None,
    host: str = LOCALHOST,
    base_url: str = "http://testserver",
    root_path: str = "",
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = False,
    **options: Any,
) -> AsyncIterator[SessionClient]:
    """Start an embedded admin ASGI app with LifespanManager and yield a SessionClient."""
    cfg = config or AdminConfig(
        run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET, **(config_options or {})
    )
    who = person or Principal(name=OWNER, user_id=OWNER, roles=(ADMINISTRATOR,))
    resolver = auth if auth is not None else (lambda request: who)
    app = create_admin_app(cfg, database=db, auth=resolver, **options)
    merged_headers = {"Host": host, **(headers or {})}
    async with (
        LifespanManager(app),
        SessionClient(
            transport=httpx2.ASGITransport(app=app, root_path=root_path),
            base_url=base_url,
            headers=merged_headers,
            follow_redirects=follow_redirects,
        ) as client,
    ):
        client.app = app
        yield client


def hidden(page: str, name: str) -> str:
    """The value of the hidden input `name` of a rendered page."""
    found = re.search(rf'name="{name}" value="([^"]*)"', page)
    assert found, page[:600]
    return html_lib.unescape(found.group(1))


@asynccontextmanager
async def failpoint_database(
    prefix: str = "admin_fp",
) -> AsyncIterator[AsyncDatabase[Any]]:
    """Open a throwaway database with a unique appName so failpoints affect only it."""
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    name = unique_database_name(prefix)
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        await client.close()
        await asyncio.sleep(0)


async def keep_edit_log_in_database(client: AdminClient) -> None:
    """Give a local panel the edit log of a server run. The local panel keeps
    its log in memory; a test of the log in the service collection (what a
    failing write does, what an entry holds there) needs the database one."""
    state = client.app.state.admin
    await state.ensure(None)
    if state.journal is not None:
        state.journal = Journal(state.database)


def mount_approval_pages(app: Any) -> None:
    """Mount the Beta-1-hidden ApprovalPages routes onto a server-mode test app."""
    from fastapi.responses import HTMLResponse

    from beanie.platform.admin._account_pages import AccountPages
    from beanie.platform.admin._app import PageRenderer
    from beanie.platform.admin._approval_pages import ApprovalPages
    from beanie.platform.admin._sessions import SessionAuth

    state = app.state.admin
    assert isinstance(state.authenticator, SessionAuth)
    render = PageRenderer(
        state, state.config, state.authenticator, state.config.run
    )
    approvals_ui = ApprovalPages(
        AccountPages(state, render, state.authenticator)
    )
    app.get(
        "/admin/approvals", response_class=HTMLResponse, response_model=None
    )(approvals_ui.show)
    for key in ("approve", "reject", "restore"):
        app.post(
            f"/admin/approvals/{key}",
            response_class=HTMLResponse,
            response_model=None,
        )(approvals_ui.act(key))


def with_edit_log_in_database(
    make_client: Callable[..., Any],
) -> Callable[..., Any]:
    """A `make_client` whose panels keep their edit log in the database (a
    module that tests the log there overrides the fixture with it)."""

    async def make(*args: Any, **options: Any) -> AdminClient:
        client: AdminClient = await make_client(*args, **options)
        await keep_edit_log_in_database(client)
        return client

    return make


async def refuse_edit_log_writes(
    db: AsyncDatabase[Any], action: str | None = None
) -> None:
    """Attach a validator on the journal collection so writes fail as if the DB user lacks write rights."""
    validator: dict[str, Any] = (
        {"$jsonSchema": {"maxProperties": 0}}
        if action is None
        else {"action": {"$ne": action}}
    )
    journal = journal_collection("_beanie_admin")
    if journal in await db.list_collection_names():
        await db.command("collMod", journal, validator=validator)
    else:
        await db.create_collection(journal, validator=validator)


def parse_css_declarations(body: str) -> list[tuple[str, str]]:
    """Parse ``prop: value;`` pairs from a CSS rule body in declaration order."""
    pairs: list[tuple[str, str]] = []
    for raw in body.split(";"):
        chunk = re.sub(r"/\*.*?\*/", "", raw, flags=re.S).strip()
        if ":" not in chunk:
            continue
        prop, value = chunk.split(":", 1)
        pairs.append((prop.strip(), value.strip()))
    return pairs


def css_rule_declarations(css: str, selector: str) -> list[tuple[str, str]]:
    """Return ordered ``(property, value)`` declarations for top-level ``selector``."""
    found: list[tuple[str, str]] = []
    for match in re.finditer(r"(?m)^([^{}@]+)\{([^{}]*)\}", css):
        selectors = [s.strip() for s in match.group(1).split(",")]
        if selector in selectors:
            found.extend(parse_css_declarations(match.group(2)))
    return found


def phone_rule_declarations(
    css: str, selector: str, max_width: int = 760
) -> list[tuple[str, str]]:
    """Return ordered ``(property, value)`` declarations for ``selector`` inside
    ``@media (max-width: Npx)`` blocks where ``N <= max_width``."""
    found: list[tuple[str, str]] = []
    for query in re.finditer(r"@media \(max-width: (\d+)px\) \{", css):
        if int(query.group(1)) > max_width:
            continue
        depth, end = 1, query.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        block = css[query.end() : end - 1]
        for rule in re.finditer(r"([^{}]+)\{([^{}]*)\}", block):
            if selector in [s.strip() for s in rule.group(1).split(",")]:
                found.extend(parse_css_declarations(rule.group(2)))
    return found
