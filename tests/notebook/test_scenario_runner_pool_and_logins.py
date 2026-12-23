"""Scenario tests for multi-runner RunnerPool isolation, config validation, and named notebook logins."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2
import pytest

from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie.exceptions import AdminSettingsError, ContainerError, NotebookError
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import RunnerClient, build_app
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.login import parse_login
from beanie.notebook._container.pool import RunnerPool, pick_runner
from beanie.notebook._container.runner import NamedLogin, Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.platform.access._role import AccessRole, Collections
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._notebook_rights import login_name_for
from tests.support.admin import SERVER_SECRET
from tests.support.database import dsn_with_database
from tests.support.notebook_runner import fine_login
from tests.support.servers import closed_url

pytestmark = pytest.mark.scenario

IMAGE = "registry.example/beanie-notebook@sha256:" + "e" * 64
RUNNER_TOKEN_A = "a" * 40
RUNNER_TOKEN_B = "b" * 40
RUNNER_TOKEN_C = "c" * 40
GATEWAY_TOKEN = "g" * 40


class QuietPanel:
    async def event(self, event: dict[str, Any]) -> None:
        await asyncio.sleep(0)


def _make_runner(runner_id: str) -> Runner:
    return Runner(
        FakeExecutor(kernel=True),
        RunnerConfig(
            runner_id=runner_id,
            images={"default": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        QuietPanel(),
    )


async def test_runner_pool_rendezvous_hashing_failure_isolation_and_config_guards() -> (
    None
):
    """NB-29: RunnerPool pins users stably, isolates down-runner failures naming the runner, and validates config."""
    addr_a = "http://runner-alpha.invalid"
    addr_b = "http://runner-beta.invalid"
    addr_c = "http://runner-gamma.invalid"
    runners_list = [addr_a, addr_b, addr_c]

    # Pick two people who hash to DIFFERENT runners
    ana = "ana"
    ana_addr = pick_runner(ana, runners_list)
    bob = next(
        f"bob-{idx}"
        for idx in range(50)
        if pick_runner(f"bob-{idx}", runners_list) != ana_addr
    )
    bob_addr = pick_runner(bob, runners_list)
    assert ana_addr != bob_addr

    # Order-independent stable rendezvous hashing
    assert pick_runner(ana, list(reversed(runners_list))) == ana_addr
    assert pick_runner(bob, list(reversed(runners_list))) == bob_addr

    # Build a 3-runner pool where ana's runner points to a closed (down) URL and bob's runner is live
    clients: dict[str, RunnerClient] = {}
    down_url = closed_url()
    for addr, tok, rid in (
        (addr_a, RUNNER_TOKEN_A, "alpha"),
        (addr_b, RUNNER_TOKEN_B, "beta"),
        (addr_c, RUNNER_TOKEN_C, "gamma"),
    ):
        if addr == ana_addr:
            clients[addr] = RunnerClient(down_url, tok)
        else:
            app = build_app(_make_runner(rid), tok)
            clients[addr] = RunnerClient(
                addr,
                tok,
                client=httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url=addr
                ),
            )

    pool = RunnerPool(clients)
    try:
        # bob succeeds unaffected on their live runner
        bob_session = await pool.start(bob, "book-bob")
        assert bob_session["session"]

        # ana fails with ContainerError naming ana's runner
        with pytest.raises(ContainerError) as err:
            await pool.start(ana, "book-ana")
        assert ana_addr in str(err.value) or down_url in str(err.value)
        assert err.value.beanie_hint
    finally:
        for client in clients.values():
            await client.aclose()

    # Invalid runner/token configs raise AdminSettingsError with actionable hints
    # 1. Both notebook_runner and notebook_runners set
    with pytest.raises(AdminSettingsError) as both_err:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_runner=addr_a,
                notebook_runners=(addr_b,),
                notebook_runner_token=RUNNER_TOKEN_A,
                notebook_gateway_token=GATEWAY_TOKEN,
            )
        )
    assert both_err.value.beanie_hint

    # 2. Duplicate runner addresses
    with pytest.raises(AdminSettingsError) as dup_err:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_runners=(addr_a, addr_a),
                notebook_runner_token=RUNNER_TOKEN_A,
                notebook_gateway_token=GATEWAY_TOKEN,
            )
        )
    assert dup_err.value.beanie_hint

    # 3. Mismatched per-runner token count
    with pytest.raises(AdminSettingsError) as mismatch_err:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_runners=(addr_a, addr_b),
                notebook_runner_tokens=(RUNNER_TOKEN_A,),
                notebook_gateway_token=GATEWAY_TOKEN,
            )
        )
    assert mismatch_err.value.beanie_hint

    # 4. Short token (< 24 chars)
    with pytest.raises(AdminSettingsError) as short_err:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_runner=addr_a,
                notebook_runner_token="short",
                notebook_gateway_token=GATEWAY_TOKEN,
            )
        )
    assert short_err.value.beanie_hint

    # 5. notebook_runner_token == notebook_gateway_token
    with pytest.raises(AdminSettingsError) as same_err:
        create_admin_app(
            AdminConfig(
                run=RunMode.SERVER,
                secret=SERVER_SECRET,
                notebook=NotebookMode.CONTAINER,
                notebook_runner=addr_a,
                notebook_runner_token=GATEWAY_TOKEN,
                notebook_gateway_token=GATEWAY_TOKEN,
            )
        )
    assert same_err.value.beanie_hint


async def test_named_notebook_logins_route_single_role_and_refuse_conflicts() -> (
    None
):
    """NB-34: Single named login routes cleanly; conflicting named logins raise NotebookError(code='login');
    runner rejects unknown named login."""
    sales_role = AccessRole(
        name="sales_analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="sales_ro",
    )
    finance_role = AccessRole(
        name="finance_analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="finance_ro",
    )

    class _RolesAccounts:
        def __init__(self, table: dict[str, list[AccessRole]]) -> None:
            self._table = table

        async def roles_of(self, owner: str) -> list[AccessRole]:
            await asyncio.sleep(0)
            return self._table[owner]

    accounts = _RolesAccounts(
        {
            "ana": [sales_role],
            "both": [sales_role, finance_role],
        }
    )

    async def _get_accounts() -> _RolesAccounts:
        await asyncio.sleep(0)
        return accounts

    state = SimpleNamespace(
        accounts=_get_accounts,
        non_sensitive=lambda: frozenset(),
    )
    produce_login = login_name_for(state, RunMode.SERVER)

    # 1. Single role -> resolves to "sales_ro"
    assert await produce_login("ana") == "sales_ro"

    # 2. Conflicting named logins across a user's roles -> NotebookError(code="login") naming both + hint
    with pytest.raises(NotebookError) as conflict_err:
        await produce_login("both")
    assert conflict_err.value.beanie_code == "login"
    assert "sales_ro" in str(conflict_err.value)
    assert "finance_ro" in str(conflict_err.value)
    assert conflict_err.value.beanie_hint

    # 3. Runner with named logins routes configured login and refuses unconfigured named login
    class NamedRelay:
        def __init__(self, login_name: str, opened: list[str]) -> None:
            self._login_name = login_name
            self._opened = opened

        async def open(
            self, session_id: str, person: str, *, uid: int | None = None
        ) -> str:
            self._opened.append(self._login_name)
            return f"/run/beanie/relay/{self._login_name}-{session_id}.sock"

        async def close(self, session_id: str) -> None:
            await asyncio.sleep(0)

        async def close_all(self) -> None:
            await asyncio.sleep(0)

    def _with_creds(uri: str, user: str) -> str:
        parts = urlsplit(uri)
        return urlunsplit(
            parts._replace(netloc=f"{user}:secret@{parts.netloc}")
        )

    sales_uri = _with_creds(dsn_with_database("sales_nb_db"), "sales_ro")
    finance_uri = _with_creds(dsn_with_database("finance_nb_db"), "finance_ro")
    opened: list[str] = []
    runner = Runner(
        FakeExecutor(kernel=True),
        RunnerConfig(
            runner_id="named-logins",
            images={"default": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        QuietPanel(),
        login_check=fine_login,
        logins={
            "sales_ro": NamedLogin(
                uri=sales_uri,
                login=parse_login(sales_uri),
                relay=NamedRelay("sales_ro", opened),
            ),
            "finance_ro": NamedLogin(
                uri=finance_uri,
                login=parse_login(finance_uri),
                relay=NamedRelay("finance_ro", opened),
            ),
        },
    )
    try:
        started = await runner.start("ana", "nb-sales", login="sales_ro")
        assert started["session"]
        assert opened == ["sales_ro"]

        with pytest.raises(ContainerError) as missing_login:
            await runner.start("bob", "nb-unknown", login="nonexistent_ro")
        assert missing_login.value.beanie_code == "login"
        assert "nonexistent_ro" in str(missing_login.value)
        assert missing_login.value.beanie_hint
    finally:
        await runner.close()

    # 4. Runner configured with login in config but missing its URI fails at init
    with pytest.raises(ContainerError) as missing_uri_err:
        Runner(
            FakeExecutor(kernel=True),
            RunnerConfig(
                runner_id="missing-uri",
                images={"default": IMAGE},
                defaults=DEFAULTS,
                caps=DEFAULTS,
                relay_directory="/run/beanie/relay",
                lease_seconds=30.0,
                login=parse_login(sales_uri),
            ),
            QuietPanel(),
            login_uri=None,
        )
    assert missing_uri_err.value.beanie_hint
