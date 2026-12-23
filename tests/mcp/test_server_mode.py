"""Feature tests for MCP server mode: run validation, policy narrowing, router, and multi-client HTTP."""

import asyncio
import datetime as dt
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

import beanie.platform.mcp._router as router_module
from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie._time import utcnow
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.exceptions import AccessError, McpSettingsError
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._presets import preset
from beanie.platform.access._principal import Principal
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._router import PrincipalRouter
from beanie.platform.mcp._runtime import (
    Session,
    policy_for,
    resolve_run,
    server_router,
)
from tests.support.database import init_on, scratch_database
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
uvicorn = pytest.importorskip("uvicorn")
transport = pytest.importorskip("mcp.client.streamable_http")

COUNT = {"collection": "orders", "pipeline": [{"$count": "n"}]}


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


class _Clock:
    def __init__(self) -> None:
        self.now: dt.datetime | None = None

    def __call__(self) -> dt.datetime:
        return self.now or utcnow()


class _CountingAccounts:
    """Delegating wrapper around `Accounts` that records `find_token` calls."""

    def __init__(self, inner: Accounts) -> None:
        self._inner = inner
        self.looked_up: list[str] = []

    async def find_token(
        self, secret: str, non_sensitive: frozenset[str] = frozenset()
    ) -> Any:
        self.looked_up.append(secret)
        return await self._inner.find_token(
            secret, non_sensitive=non_sensitive
        )


async def _start_accounts(accounts: Accounts) -> Accounts:
    await accounts._start(indexes=True)
    return accounts


# -- run modes ------------------------------------------------------------------------


def test_local_run_accepts_stdio_and_loopback_hosts() -> None:
    assert resolve_run(RunMode.LOCAL, "stdio", LOCALHOST) is RunMode.LOCAL
    assert resolve_run(RunMode.LOCAL, "http", LOCALHOST) is RunMode.LOCAL
    assert resolve_run(RunMode.LOCAL, "http", "localhost") is RunMode.LOCAL
    assert resolve_run(RunMode.LOCAL, "http", "::1") is RunMode.LOCAL


def test_local_run_refuses_non_loopback_http_host() -> None:
    with pytest.raises(McpSettingsError, match="--run server") as caught:
        resolve_run(RunMode.LOCAL, "http", "0.0.0.0")
    assert caught.value.beanie_hint


def test_server_run_accepts_any_http_host_and_refuses_stdio() -> None:
    assert resolve_run(RunMode.SERVER, "http", "0.0.0.0") is RunMode.SERVER
    with pytest.raises(McpSettingsError, match="--transport http") as caught:
        resolve_run(RunMode.SERVER, "stdio", LOCALHOST)
    assert caught.value.beanie_hint


# -- policy narrowing -----------------------------------------------------------------


def _role(
    name: str = "r",
    mode: Mode = Mode.FULL,
    collections: Collections = Collections.ALL,
    **fields: Any,
) -> AccessRole:
    return AccessRole(
        name=name,
        mode=mode,
        collections=collections,
        rights=mode.rights,
        **fields,
    )


def _principal(role: AccessRole, token_mode: Mode | None = None) -> Principal:
    limit = (
        TokenLimit(mode=token_mode, rights=token_mode.rights)
        if token_mode is not None
        else None
    )
    return Principal.of("ann", [role], limit=limit)


def test_narrowest_of_server_role_and_token_mode_wins() -> None:
    config, note = policy_for(
        McpConfig(mode=Mode.FULL),
        _principal(_role(mode=Mode.NO_DELETE), Mode.FULL),
    )
    assert config.mode == "no-delete"
    assert note is not None
    assert "lowered to no-delete by your roles" in note

    config, note = policy_for(
        McpConfig(mode=Mode.READ_ONLY),
        _principal(_role(mode=Mode.FULL), Mode.FULL),
    )
    assert config.mode == "read-only"
    assert note is not None
    assert "the server mode" in note

    config, note = policy_for(
        McpConfig(mode=Mode.FULL),
        _principal(_role(mode=Mode.FULL), Mode.READ_ONLY),
    )
    assert config.mode == "read-only"
    assert note is None


def test_role_denies_append_to_server_denies() -> None:
    base = McpConfig(exclude_names=("audit",))
    principal = _principal(_role(exclude=(Name("payments"),)), Mode.READ_ONLY)
    policy = base.to_policy(principal.effective)
    assert not policy.collection_allowed("audit")
    assert not policy.collection_allowed("payments")
    assert policy.collection_allowed("orders")


def test_role_allow_list_narrows_open_server() -> None:
    principal = _principal(
        _role(collections=Collections.SELECTED, select=(Name("orders"),)),
        Mode.FULL,
    )
    policy = McpConfig().to_policy(principal.effective)
    assert policy.collection_allowed("orders")
    assert not policy.collection_allowed("customers")


def test_role_and_server_allow_lists_intersect() -> None:
    server = McpConfig(select_names=("orders", "customers"))
    overlap = _principal(
        _role(
            collections=Collections.SELECTED,
            select=(Name("orders"), Name("x")),
        ),
        Mode.FULL,
    )
    policy = server.to_policy(overlap.effective)
    assert policy.collection_allowed("orders")
    assert not policy.collection_allowed("customers")
    assert not policy.collection_allowed("x")

    disjoint = _principal(
        _role(collections=Collections.SELECTED, select=(Name("payments"),)),
        Mode.FULL,
    )
    policy = server.to_policy(disjoint.effective)
    for name in ("orders", "customers", "payments"):
        assert not policy.collection_allowed(name)


def test_prefix_patterns_keep_narrower_pattern() -> None:
    server = McpConfig(
        select_names=("customers",), select_prefixes=("orders_",)
    )
    narrow_role = _principal(
        _role(collections=Collections.SELECTED, select=(Name("orders_eu"),)),
        Mode.FULL,
    )
    policy = server.to_policy(narrow_role.effective)
    assert policy.collection_allowed("orders_eu")
    assert not policy.collection_allowed("orders_us")
    assert not policy.collection_allowed("customers")

    narrow_server = McpConfig(select_names=("orders_eu",))
    wide_role = _principal(
        _role(collections=Collections.SELECTED, select=(Prefix("orders_"),)),
        Mode.FULL,
    )
    policy = narrow_server.to_policy(wide_role.effective)
    assert policy.collection_allowed("orders_eu")
    assert not policy.collection_allowed("orders_us")


# -- router with real Accounts --------------------------------------------------------


def _echo(name: str) -> Any:
    async def _app(scope: Any, receive: Any, send: Any) -> None:
        await asyncio.sleep(0)
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": name.encode()})

    return _app


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def world(
    clock: _Clock,
) -> AsyncIterator[tuple[Accounts, dict[str, str]]]:
    async with scratch_database("mcp_world") as db:
        accounts = Accounts(db, clock=clock)
        await _start_accounts(accounts)
        editor = preset("editor").role("editor")
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(editor)
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [editor.name])
        await accounts.create_user("bob", [viewer.name])
        tokens = {
            "ann": (
                await accounts.create_token(
                    "ann", "laptop", mode=Mode.NO_DELETE
                )
            )[0],
            "bob": (await accounts.create_token("bob", "laptop"))[0],
        }
        yield accounts, tokens


def _make_router(
    accounts: Any, **options: Any
) -> tuple[PrincipalRouter, list[Any]]:
    built: list[Any] = []

    def _build(principal: Principal) -> Any:
        built.append(principal)
        return _echo(
            f"{principal.name}:{principal.effective.top_mode().value}"
        )

    return PrincipalRouter(accounts, _build, **options), built


async def _post(
    router: PrincipalRouter,
    token: str | None = None,
    client: tuple[str, int] = (LOCALHOST, 1),
) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=router, client=client),
        base_url="http://test",
    ) as http_client:
        return await http_client.post("/mcp", headers=headers)


async def test_each_token_routes_to_its_own_policy_app(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(accounts)
    assert (await _post(router, tokens["ann"])).text == "ann:no-delete"
    assert (await _post(router, tokens["bob"])).text == "bob:read-only"


async def test_missing_or_invalid_token_is_401_without_user_details(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, built = _make_router(accounts)
    for token in (None, "", "nope", tokens["ann"] + "x"):
        response = await _post(router, token)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert "ann" not in response.text
    assert built == []


async def test_app_is_built_once_per_policy_key(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, built = _make_router(accounts)
    for _ in range(3):
        await _post(router, tokens["ann"])
    assert len(built) == 1


async def test_revoked_token_is_refused_when_cache_is_zero(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(accounts, cache_seconds=0)
    assert (await _post(router, tokens["ann"])).status_code == 200
    await accounts.revoke_token("ann", "laptop")
    assert (await _post(router, tokens["ann"])).status_code == 401


async def test_cache_serves_known_token_without_hitting_database(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(accounts, cache_seconds=60)
    await _post(router, tokens["ann"])
    await accounts.revoke_token("ann", "laptop")
    assert (await _post(router, tokens["ann"])).status_code == 200


async def test_unknown_token_flood_returns_429_and_stops_db_lookups(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    counting = _CountingAccounts(accounts)
    router, _ = _make_router(
        counting, cache_seconds=60, max_failed_per_source=3, failed_window=60
    )
    for number in range(3):
        assert (await _post(router, f"junk-{number}")).status_code == 401
    for number in range(3, 10):
        assert (await _post(router, f"junk-{number}")).status_code == 429
    assert len(counting.looked_up) == 3
    assert (await _post(router, tokens["ann"])).status_code == 429


async def test_cached_known_token_still_succeeds_during_flood(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(
        accounts, cache_seconds=60, max_failed_per_source=2, failed_window=60
    )
    assert (await _post(router, tokens["ann"])).status_code == 200
    for number in range(5):
        await _post(router, f"junk-{number}")
    assert (await _post(router, tokens["ann"])).status_code == 200


async def test_full_cache_evicts_oldest_entry_only(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(accounts, cache_seconds=60, max_cached=2)
    await _post(router, tokens["ann"])
    await _post(router, tokens["bob"])
    await _post(router, "junk")
    assert len(router._cache) == 2


async def test_idle_runner_is_stopped_and_rebuilt_while_active_runner_stays(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, built = _make_router(accounts, cache_seconds=0, idle_seconds=1.5)
    await _post(router, tokens["ann"])
    await _post(router, tokens["bob"])
    assert len(router._runners) == 2
    for _ in range(50):
        await asyncio.sleep(0.2)
        await _post(router, tokens["bob"])
        if len(router._runners) == 1:
            break
    assert len(router._runners) == 1
    await _post(router, tokens["ann"])
    assert len(router._runners) == 2
    assert len(built) == 3
    assert built[0] == built[2]
    assert built[1] != built[0]


async def test_lowered_role_builds_narrower_app(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, built = _make_router(accounts, cache_seconds=0)
    assert (await _post(router, tokens["ann"])).text == "ann:no-delete"
    viewer = await accounts.get_role("viewer")
    await accounts.set_roles("ann", [viewer.name])
    assert (await _post(router, tokens["ann"])).text == "ann:read-only"
    assert len(set(built)) == 2


async def test_expired_token_is_refused(
    world: tuple[Accounts, dict[str, str]], clock: _Clock
) -> None:
    accounts, _ = world
    secret, _token = await accounts.create_token(
        "ann", "old", expires=dt.date(2090, 1, 1)
    )
    clock.now = dt.datetime(2090, 1, 2, tzinfo=dt.UTC)
    router, _ = _make_router(accounts, cache_seconds=0)
    assert (await _post(router, secret)).status_code == 401


async def test_websocket_connections_are_closed(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, _ = world
    router, _ = _make_router(accounts)
    sent: list[dict[str, Any]] = []

    async def _receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "websocket.connect"}

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await router({"type": "websocket", "headers": []}, _receive, _send)
    assert sent[0]["type"] == "websocket.close"


async def test_router_lifespan_starts_and_stops_child_apps(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    events: list[str] = []

    class _TrackedApp:
        def __init__(self, name: str) -> None:
            self.name = name
            self.router = self

        def lifespan_context(self, _app: Any) -> Any:
            outer = self

            class _Context:
                async def __aenter__(self) -> None:
                    await asyncio.sleep(0)
                    events.append(f"start {outer.name}")

                async def __aexit__(self, *exc: Any) -> None:
                    await asyncio.sleep(0)
                    events.append(f"stop {outer.name}")

            return _Context()

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            await _echo(self.name)(scope, receive, send)

    router = PrincipalRouter(
        accounts,
        lambda principal: _TrackedApp(principal.name),
        cache_seconds=0,
    )
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    seen: list[str] = []

    async def _receive() -> dict[str, Any]:
        return await queue.get()

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        seen.append(message["type"])

    await queue.put({"type": "lifespan.startup"})
    life = asyncio.create_task(router({"type": "lifespan"}, _receive, _send))
    await asyncio.sleep(0.05)
    assert (await _post(router, tokens["ann"])).text == "ann"
    assert events == ["start ann"]
    await queue.put({"type": "lifespan.shutdown"})
    await life
    assert events == ["start ann", "stop ann"]
    assert seen == ["lifespan.startup.complete", "lifespan.shutdown.complete"]


async def test_app_that_fails_lifespan_startup_raises_and_is_not_served(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world

    class _Broken:
        def __init__(self) -> None:
            self.router = self

        def lifespan_context(self, _app: Any) -> Any:
            raise RuntimeError("cannot start")

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            raise AssertionError("must not be reached")

    router = PrincipalRouter(
        accounts, lambda _principal: _Broken(), cache_seconds=0
    )
    with pytest.raises(RuntimeError, match="cannot start"):
        await _post(router, tokens["ann"])


async def test_unknown_asgi_scope_types_are_ignored(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, _ = world
    router, _ = _make_router(accounts)
    sent: list[dict[str, Any]] = []

    async def _receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        raise AssertionError("must not be read")

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await router({"type": "something-else"}, _receive, _send)
    assert sent == []


async def test_empty_token_resolves_to_no_principal(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, _ = world
    router, _ = _make_router(accounts)
    assert await router._principal("") is None


async def test_failed_lookups_expire_after_window(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    counting = _CountingAccounts(accounts)
    router, _ = _make_router(
        counting, cache_seconds=0, max_failed_per_source=2, failed_window=0.05
    )
    for number in range(4):
        await _post(router, f"junk-{number}")
    assert len(counting.looked_up) == 2
    await asyncio.sleep(0.1)
    assert (await _post(router, tokens["ann"])).status_code == 200
    assert len(counting.looked_up) == 3


async def test_full_cache_prunes_expired_entries_first(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(accounts, cache_seconds=0.02, max_cached=2)
    await _post(router, tokens["ann"])
    await _post(router, tokens["bob"])
    await asyncio.sleep(0.05)
    await _post(router, "junk")
    assert len(router._cache) == 1


async def test_concurrent_first_requests_build_single_app(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, built = _make_router(accounts, cache_seconds=60)
    first, second = await asyncio.gather(
        _post(router, tokens["ann"]), _post(router, tokens["ann"])
    )
    assert first.status_code == second.status_code == 200
    assert len(built) == 1


async def test_lifespan_without_startup_exits_quietly(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, _ = world
    router, _ = _make_router(accounts)
    sent: list[dict[str, Any]] = []

    async def _receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "lifespan.shutdown"}

    async def _send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await router({"type": "lifespan"}, _receive, _send)
    assert sent == []


async def test_flooding_source_receives_429_with_retry_after_header(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, _ = world
    router, _ = _make_router(
        accounts, cache_seconds=60, max_failed_per_source=2, failed_window=30
    )
    for number in range(2):
        await _post(router, f"junk-{number}")
    refused = await _post(router, "junk-more")
    assert refused.status_code == 429
    wait = int(refused.headers["retry-after"])
    assert 1 <= wait <= 30


async def test_flood_from_one_source_does_not_block_other_sources(
    world: tuple[Accounts, dict[str, str]],
) -> None:
    accounts, tokens = world
    router, _ = _make_router(
        accounts, cache_seconds=60, max_failed_per_source=2, failed_window=60
    )
    attacker = ("10.0.0.9", 5)
    for number in range(6):
        await _post(router, f"junk-{number}", client=attacker)
    refused = await _post(router, "junk-x", client=attacker)
    assert refused.status_code == 429
    other = ("10.0.0.7", 5)
    assert (
        await _post(router, tokens["ann"], client=other)
    ).status_code == 200
    assert (
        await _post(router, tokens["bob"], client=other)
    ).status_code == 200


def test_source_falls_back_to_token_prefix_without_client_address() -> None:
    router, _ = _make_router(None)
    scope: dict[str, Any] = {"type": "http", "headers": []}
    assert router._source(scope, "aaaaaaaa-9") == "token:aaaaaaaa"
    assert router._source(scope, "bbbbbbbb-1") == "token:bbbbbbbb"
    assert router._source({"client": ("1.2.3.4", 5)}, "x") == "ip:1.2.3.4"


def test_failed_source_table_caps_at_max_sources() -> None:
    router, _ = _make_router(None, cache_seconds=0)
    for number in range(router_module.MAX_SOURCES + 5):
        router._note_failure(f"ip:{number}")
    assert len(router._failed) == router_module.MAX_SOURCES


# -- multi-client real HTTP server ----------------------------------------------------


@asynccontextmanager
async def _serving(
    db: AsyncDatabase[Any],
    config: McpConfig,
    audit: MemoryAudit,
    *,
    cache_seconds: float = 0,
    models: Sequence[type[Document]] | None = None,
) -> AsyncIterator[tuple[str, Accounts]]:
    session = Session(
        db,
        Privileges(),
        cast(Any, audit),
        QueryStore(),
        config,
        MODELS if models is None else models,
    )
    await _start_accounts(session.accounts)
    router = server_router(
        session, config, LOCALHOST, cache_seconds=cache_seconds
    )
    port = closed_port()
    server = uvicorn.Server(
        uvicorn.Config(router, host=LOCALHOST, port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield f"http://{LOCALHOST}:{port}/mcp", session.accounts
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def _connected(url: str, token: str) -> AsyncIterator[Any]:
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, timeout=30
        ) as client,
        transport.streamable_http_client(url, http_client=client) as (
            read,
            write,
        ),
        mcp.ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


class Customer(Document):
    n: int = 0

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (Order, Customer)


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_sm") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many([{"n": i} for i in range(3)])
        yield db


async def test_clients_receive_distinct_tools_policy_and_audit_identity(
    shop: AsyncDatabase[Any],
) -> None:
    audit = MemoryAudit()
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    async with _serving(shop, config, audit) as (url, accounts):
        editor = preset("editor").role("editor")
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(editor)
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [editor.name])
        await accounts.create_user("bob", [viewer.name])
        people = {(await accounts.get_user(n)).id for n in ("ann", "bob")}
        ann, _ = await accounts.create_token(
            "ann", "laptop", mode=Mode.NO_DELETE
        )
        bob, _ = await accounts.create_token("bob", "laptop")
        async with _connected(url, ann) as client:
            ann_tools = {t.name for t in (await client.list_tools()).tools}
            ann_policy = await client.call_tool(
                "describe", {"topic": "policy"}
            )
            ann_count = await client.call_tool("query", COUNT)
        async with _connected(url, bob) as client:
            bob_tools = {t.name for t in (await client.list_tools()).tools}
            bob_policy = await client.call_tool(
                "describe", {"topic": "policy"}
            )
            await client.call_tool("query", COUNT)
    assert "change" in ann_tools
    assert "change" not in bob_tools
    assert ann_policy.structured_content["mode"] == "no-delete"
    assert bob_policy.structured_content["mode"] == "read-only"
    assert "token for every client" in ann_policy.structured_content["auth"]
    assert ann_count.structured_content["documents"] == [{"n": 3}]
    assert {event.user for event in audit.events} == people


async def test_service_collection_stays_hidden_even_for_full_admin_token(
    shop: AsyncDatabase[Any],
) -> None:
    audit = MemoryAudit()
    config = McpConfig(mode=Mode.FULL, run=RunMode.SERVER)
    async with _serving(shop, config, audit) as (url, accounts):
        await accounts.create_user("root", [ADMINISTRATOR.name])
        token, _ = await accounts.create_token("root", "t", mode=Mode.FULL)
        async with _connected(url, token) as client:
            database = await client.call_tool("describe", {})
            looked = await client.call_tool(
                "query", {"collection": SERVICE_COLLECTION}
            )
    assert SERVICE_COLLECTION not in str(database.structured_content)
    assert looked.is_error is True
    assert looked.structured_content["ok"] is False
    assert SERVICE_COLLECTION in looked.structured_content["error"]
    assert "List the collections" in looked.structured_content["hint"]


async def test_token_mode_above_server_ceiling_is_lowered_with_note(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER)
    async with _serving(shop, config, MemoryAudit()) as (url, accounts):
        await accounts.create_user("cy", [ADMINISTRATOR.name])
        token, _ = await accounts.create_token("cy", "t", mode=Mode.FULL)
        async with _connected(url, token) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            policy = await client.call_tool("describe", {"topic": "policy"})
    assert "change" not in tools
    assert policy.structured_content["mode"] == "read-only"
    assert "lowered to read-only" in policy.structured_content["mode_note"]


async def test_revoked_token_loses_access_while_server_runs(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.SERVER)
    async with _serving(shop, config, MemoryAudit()) as (url, accounts):
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [viewer.name])
        token, _ = await accounts.create_token("ann", "laptop")
        async with httpx2.AsyncClient() as client:
            headers = {"Authorization": f"Bearer {token}"}
            before = await client.post(url, json={}, headers=headers)
            await accounts.revoke_token("ann", "laptop")
            after = await client.post(url, json={}, headers=headers)
    assert before.status_code != 401
    assert after.status_code == 401


async def test_no_session_is_issued_so_none_can_be_taken_over(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.NO_DELETE, run=RunMode.SERVER)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    start = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    async with (
        _serving(shop, config, MemoryAudit()) as (url, accounts),
        httpx2.AsyncClient() as client,
    ):
        editor = preset("editor").role("editor")
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(editor)
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [editor.name])
        await accounts.create_user("bob", [viewer.name])
        ann, _ = await accounts.create_token("ann", "laptop")
        bob, _ = await accounts.create_token("bob", "laptop")
        opened = await client.post(
            url,
            json=start,
            headers={**headers, "Authorization": f"Bearer {ann}"},
        )
        issued = "mcp-session-id" in opened.headers
        listing = await client.post(
            url,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={
                **headers,
                "Authorization": f"Bearer {bob}",
                "Mcp-Session-Id": "taken-from-ann",
            },
        )
    assert issued is False
    assert listing.status_code == 200


async def test_a_call_works_on_another_server_than_the_one_that_was_started_on(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(mode=Mode.READ_ONLY, run=RunMode.SERVER)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    start = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    async with (
        _serving(shop, config, MemoryAudit()) as (first_url, accounts),
        _serving(shop, config, MemoryAudit()) as (second_url, _),
        httpx2.AsyncClient() as client,
    ):
        viewer = preset("viewer").role("viewer")
        await accounts.create_role(viewer)
        await accounts.create_user("ann", [viewer.name])
        token, _ = await accounts.create_token("ann", "laptop")
        auth = {**headers, "Authorization": f"Bearer {token}"}
        opened = await client.post(first_url, json=start, headers=auth)
        assert opened.status_code == 200
        carried = {}
        if "mcp-session-id" in opened.headers:
            carried = {"Mcp-Session-Id": opened.headers["mcp-session-id"]}
        elsewhere = await client.post(
            second_url, json=listing, headers={**auth, **carried}
        )
        bare = await client.post(second_url, json=listing, headers=auth)
    for answer in (elsewhere, bare):
        assert answer.status_code == 200
        assert '"query"' in answer.text


async def test_per_collection_role_rights_and_denials_are_enforced_over_server(
    shop: AsyncDatabase[Any],
) -> None:
    await shop["customers"].insert_many([{"n": i} for i in range(3)])
    config = McpConfig(mode=Mode.FULL, run=RunMode.SERVER)
    async with _serving(
        shop, config, MemoryAudit(), models=[Order, Customer]
    ) as (
        url,
        accounts,
    ):
        orders_edit = AccessRole(
            name="orders-edit",
            mode=Mode.NO_DELETE,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights={Right.READ, Right.QUERY, Right.EDIT},
        )
        customers_read = AccessRole(
            name="customers-read",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("customers"),),
            rights={Right.READ, Right.QUERY},
        )
        await accounts.create_role(orders_edit)
        await accounts.create_role(customers_read)
        await accounts.create_user(
            "ann", [orders_edit.name, customers_read.name]
        )
        with pytest.raises(AccessError, match="above the mode of the person"):
            await accounts.create_token("ann", "wide", mode=Mode.FULL)
        secret, _ = await accounts.create_token(
            "ann",
            "laptop",
            rights={Right.READ, Right.QUERY, Right.EDIT},
        )
        change = {
            "way": "query",
            "step": "update",
            "filter": {"n": 0},
            "update": {"$set": {"seen": True}},
            "dry_run": True,
        }
        async with _connected(url, secret) as client:
            on_orders = await client.call_tool(
                "change", {**change, "collection": "orders"}
            )
            on_customers = await client.call_tool(
                "change", {**change, "collection": "customers"}
            )
            read_customers = await client.call_tool(
                "query", {**COUNT, "collection": "customers"}
            )
    assert not on_orders.is_error
    assert on_customers.is_error
    assert (
        "Change is not among the rights you hold on 'customers'"
        in on_customers.content[0].text
    )
    assert not read_customers.is_error


async def test_a_token_of_an_administrator_never_sees_the_saved_queries_of_others(
    shop: AsyncDatabase[Any],
) -> None:
    await shop["orders"].insert_many([{"n": 9, "card": "4111"}])
    config = McpConfig(mode=Mode.FULL, run=RunMode.SERVER)
    async with _serving(shop, config, MemoryAudit()) as (url, accounts):
        editor = preset("editor").role("editor")
        await accounts.create_role(editor)
        await accounts.create_user("root", [ADMINISTRATOR.name])
        await accounts.create_user("ann", [editor.name])
        narrow, _ = await accounts.create_token(
            "root", "narrow", mode=Mode.READ_ONLY
        )
        wide, _ = await accounts.create_token("root", "wide")
        mine, _ = await accounts.create_token(
            "ann", "mine", mode=Mode.NO_DELETE
        )
        ask = {
            "collection": "orders",
            "pipeline": [{"$match": {"n": 9}}],
        }
        async with _connected(url, mine) as client:
            saved = await client.call_tool(
                "saved",
                {
                    "action": "save",
                    "name": "ann-q",
                    "collection": "orders",
                    "pipeline": [{"$limit": 1}],
                },
            )
            assert not saved.is_error
        async with _connected(url, narrow) as client:
            listed = await client.call_tool("saved", {"action": "list"})
        async with _connected(url, wide) as client:
            allowed = await client.call_tool("query", ask)
            listed_wide = await client.call_tool("saved", {"action": "list"})
    assert "ann-q" not in listed.content[0].text
    assert "4111" in allowed.content[0].text
    assert "ann-q" not in listed_wide.content[0].text
