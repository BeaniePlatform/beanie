"""Shared test helpers for MCP server/client HTTP sessions and refusal checks (helpers only, never models)."""

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
from click.testing import CliRunner, Result
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._probes import Probes
from beanie._rights import Right
from beanie._rights_patterns import Matcher, Name, Prefix
from beanie.executors.cli import cli
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import AuditSink, MemoryAudit
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import LOCAL_ROLE, Session, server_router
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.servers import LOCALHOST, closed_port

MODEL_NOTE = (
    ". A collection is shown only with a model: give it with --models "
    "(make the models with `beanie generate models` or `beanie generate "
    "app`)."
)
"""The end of the hint of a refusal that names a collection."""


def assert_refused(answer: Mapping[str, Any], *keywords: str) -> None:
    """Assert that an MCP tool answer refused the request with non-empty error text and hint."""
    assert answer["ok"] is False
    error = answer.get("error")
    assert isinstance(error, str)
    assert error.strip()
    hint = answer.get("hint")
    assert isinstance(hint, str)
    assert hint.strip()
    for word in keywords:
        assert word.lower() in error.lower()


_RIGHT_WORDS: dict[str, Right] = {
    "view": Right.READ,
    "read": Right.READ,
    "query": Right.QUERY,
    "aggregate": Right.QUERY,
    "add": Right.CREATE,
    "insert": Right.CREATE,
    "create": Right.CREATE,
    "change": Right.EDIT,
    "update": Right.EDIT,
    "edit": Right.EDIT,
    "delete": Right.DELETE,
    "export": Right.EXPORT,
    "history": Right.HISTORY,
}


def _matcher(text: str) -> Matcher:
    if text.endswith("*"):
        return Prefix(text[:-1])
    return Name(text)


def _role_from_grants(grants: tuple[str | AccessRole, ...]) -> AccessRole:
    if not grants:
        return LOCAL_ROLE
    if len(grants) == 1 and isinstance(grants[0], AccessRole):
        return grants[0]
    rights: set[Right] = set()
    select: list[Matcher] = []
    all_collections = False
    for item in grants:
        if isinstance(item, AccessRole):
            rights |= set(item.rights)
            if item.collections is Collections.ALL:
                all_collections = True
            else:
                select.extend(item.select)
            continue
        where, _, words = item.partition(":")
        where = where.strip()
        if where == "*":
            all_collections = True
        else:
            select.append(_matcher(where))
        for word in words.split(","):
            key = word.strip().lower()
            if key:
                rights.add(_RIGHT_WORDS[key])
    if Right.DELETE in rights:
        mode = Mode.FULL
    elif rights & {Right.CREATE, Right.EDIT}:
        mode = Mode.NO_DELETE
    else:
        mode = Mode.READ_ONLY
    return AccessRole(
        name="local",
        mode=mode,
        collections=(
            Collections.ALL if all_collections else Collections.SELECTED
        ),
        select=() if all_collections else tuple(select),
        rights=frozenset(rights),
    )


class LocalAssistant:
    """One local MCP assistant with a grant and its resulting toolbox."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: str | AccessRole,
        models: Sequence[type[Document]] = (),
        privileges: Privileges | None = None,
        audit: AuditSink | None = None,
        store: QueryStore | None = None,
        owner: str | None = None,
        **config: Any,
    ) -> None:
        self.audit: AuditSink = audit if audit is not None else MemoryAudit()
        cfg = dict(config)
        if "local_role" not in cfg:
            cfg["local_role"] = _role_from_grants(grant)
        self.session = Session(
            db,
            privileges or Privileges(),
            self.audit,
            store if store is not None else QueryStore(),
            McpConfig(run=RunMode.LOCAL, **cfg),
            models,
        )
        self.box: Toolbox = self.session.local_toolbox(auth="stdio")
        if owner is not None:
            self.box.owner = owner

    @property
    def tools(self) -> list[str]:
        return [tool.name for tool in self.box.tools()]

    async def call(self, tool: str, request: dict[str, Any]) -> dict[str, Any]:
        return await self.box.call(tool, request)


def invoke_mcp(*args: str) -> Result:
    """Invoke `beanie mcp ...` through Click's CliRunner."""
    return CliRunner().invoke(cli, ["mcp", *args])


def write_mcp_config(tmp_path: Path, text: str) -> str:
    """Write a `beanie.toml` file under `tmp_path` and return its path string."""
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


@asynccontextmanager
async def _listening(
    app: Any,
    *,
    proxy_headers: bool = True,
    forwarded_allow_ips: str | None = None,
) -> AsyncIterator[str]:
    """Run `app` in a real uvicorn instance on a free loopback port and yield its MCP url."""
    import uvicorn

    port = closed_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=LOCALHOST,
            port=port,
            log_level="error",
            proxy_headers=proxy_headers,
            forwarded_allow_ips=forwarded_allow_ips,
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield f"http://{LOCALHOST}:{port}/mcp"
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def serving(
    db: AsyncDatabase[Any],
    config: McpConfig,
    audit: AuditSink,
    *,
    cache_seconds: float = 0,
    models: Sequence[type[Document]] = (),
    store: QueryStore | None = None,
    proxy_headers: bool = True,
    forwarded_allow_ips: str | None = None,
    probes: bool = False,
) -> AsyncIterator[tuple[str, Accounts]]:
    """Run a real MCP server-mode uvicorn instance on loopback and yield `(url, accounts)`.

    `proxy_headers` and `forwarded_allow_ips` are those of `beanie mcp`;
    `store` holds the saved queries of the instance; `probes` puts `/health` and
    `/ready` before the token check, as `beanie mcp` does."""
    session = Session(
        db,
        Privileges(),
        audit,
        store if store is not None else QueryStore(),
        config,
        models,
    )
    await session.accounts._start(indexes=True)
    router = server_router(
        session, config, LOCALHOST, cache_seconds=cache_seconds
    )
    app = Probes(router, session.ping, cache_seconds=0) if probes else router
    async with _listening(
        app,
        proxy_headers=proxy_headers,
        forwarded_allow_ips=forwarded_allow_ips,
    ) as url:
        yield url, session.accounts


@asynccontextmanager
async def serving_local(
    db: AsyncDatabase[Any],
    config: McpConfig,
    audit: AuditSink,
    *,
    models: Sequence[type[Document]] = (),
    store: QueryStore | None = None,
) -> AsyncIterator[str]:
    """Run a real MCP local-mode uvicorn instance (no login) on loopback and yield its url."""
    from beanie.platform.mcp._server import http_app

    session = Session(
        db,
        Privileges(),
        audit,
        store if store is not None else QueryStore(),
        config,
        models,
    )
    toolbox = session.local_toolbox()
    app = Probes(http_app(toolbox, host=LOCALHOST), session.ping)
    async with _listening(app) as url:
        yield url


@asynccontextmanager
async def connected(url: str, secret: str | None) -> AsyncIterator[Any]:
    """Open a streamable HTTP MCP client session against `url`, with a bearer token when `secret` is given."""
    import mcp
    from mcp.client import streamable_http

    headers = {} if secret is None else {"Authorization": f"Bearer {secret}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=30) as client,
        streamable_http.streamable_http_client(url, http_client=client) as (
            read,
            write,
        ),
        mcp.ClientSession(read, write) as opened,
    ):
        await opened.initialize()
        yield opened
