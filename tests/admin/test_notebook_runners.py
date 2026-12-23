"""Feature tests for multi-runner notebook pools: stable hashing, failover, reset, and settings."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

import click
import httpx2
import pytest

from beanie.exceptions import AdminSettingsError, ContainerError
from beanie.executors._admin_server import AdminSettings
from beanie.executors._config import META_KEY
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import RunnerClient, build_app
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.pool import RunnerPool, pick_runner
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from tests.support.admin import KEY
from tests.support.database import server_dsn
from tests.support.servers import closed_url

pytestmark = pytest.mark.feature

IMAGE = "registry.example/beanie-notebook@sha256:" + "f" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40
PEOPLE = [f"person-{n}" for n in range(1000)]


def test_a_person_gets_the_same_runner_every_time() -> None:
    runners = ["http://a", "http://b", "http://c"]
    first = {p: pick_runner(p, runners) for p in PEOPLE[:100]}
    again = {p: pick_runner(p, list(reversed(runners))) for p in PEOPLE[:100]}
    assert first == again


def test_the_people_are_spread_over_the_runners() -> None:
    counts = Counter(pick_runner(p, ["http://a", "http://b"]) for p in PEOPLE)
    assert set(counts) == {"http://a", "http://b"}
    assert all(400 < n < 600 for n in counts.values())


def test_a_new_runner_takes_people_only_for_itself() -> None:
    before = {p: pick_runner(p, ["http://a", "http://b"]) for p in PEOPLE}
    after = {
        p: pick_runner(p, ["http://a", "http://b", "http://c"]) for p in PEOPLE
    }
    moved = {p for p in PEOPLE if before[p] != after[p]}
    assert moved
    assert all(after[p] == "http://c" for p in moved)
    assert len(moved) < 450


def test_a_removed_runner_moves_only_its_own_people() -> None:
    before = {
        p: pick_runner(p, ["http://a", "http://b", "http://c"]) for p in PEOPLE
    }
    after = {p: pick_runner(p, ["http://a", "http://c"]) for p in PEOPLE}
    moved = {p for p in PEOPLE if before[p] != after[p]}
    assert moved
    assert all(before[p] == "http://b" for p in moved)


def test_a_pool_needs_a_runner_and_the_pick_needs_an_address() -> None:
    with pytest.raises(AdminSettingsError, match="at least one") as caught:
        pick_runner("ana", [])
    assert "notebook_runners" in caught.value.beanie_hint
    with pytest.raises(AdminSettingsError, match="at least one"):
        RunnerPool({})


class QuietPanel:
    async def event(self, event: dict[str, Any]) -> None:
        await asyncio.sleep(0)


def _one_runner(name: str) -> tuple[Runner, FakeExecutor]:
    executor = FakeExecutor(kernel=True)
    runner = Runner(
        executor,
        RunnerConfig(
            runner_id=name,
            images={"default": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
        ),
        QuietPanel(),
        start_timeout=2,
        cancel_grace=0.2,
    )
    return runner, executor


def _pool_of(
    *names: str, down: tuple[str, ...] = ()
) -> tuple[RunnerPool, dict[str, Runner], list[httpx2.AsyncClient]]:
    runners: dict[str, Runner] = {}
    clients: dict[str, RunnerClient] = {}
    https: list[httpx2.AsyncClient] = []
    for name in names:
        runner, _ = _one_runner(name)
        runners[name] = runner
        if name in down:
            http = httpx2.AsyncClient(base_url=closed_url())
            https.append(http)
            clients[name] = RunnerClient(name, RUNNER_TOKEN, client=http)
        else:
            app = build_app(runner, RUNNER_TOKEN)
            http = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=name
            )
            https.append(http)
            clients[name] = RunnerClient(name, RUNNER_TOKEN, client=http)
    return RunnerPool(clients), runners, https


async def _close(
    runners: dict[str, Runner], https: list[httpx2.AsyncClient]
) -> None:
    for runner in runners.values():
        await runner.close()
    for http in https:
        await http.aclose()


def _two_people_on_different_runners(names: list[str]) -> dict[str, str]:
    chosen: dict[str, str] = {}
    for person in PEOPLE:
        chosen.setdefault(pick_runner(person, names), person)
        if len(chosen) == len(names):
            return chosen
    raise AssertionError("no spread")


async def test_a_person_starts_on_their_own_runner_only() -> None:
    names = ["http://a", "http://b"]
    pool, runners, https = _pool_of(*names)
    try:
        people = _two_people_on_different_runners(names)
        for person in people.values():
            await pool.start(person, "nb1")
        for name in names:
            assert len(runners[name].table.sessions()) == 1
        for person in people.values():
            listing = await pool.listing(person)
            assert [s["notebook"] for s in listing["sessions"]] == ["nb1"]
    finally:
        await _close(runners, https)


async def test_a_runner_that_is_down_is_named_and_the_other_works() -> None:
    names = ["http://a", "http://b"]
    pool, runners, https = _pool_of(*names, down=("http://b",))
    try:
        people = _two_people_on_different_runners(names)
        ok = await pool.start(people["http://a"], "nb1")
        assert ok["session"]
        with pytest.raises(ContainerError) as raised:
            await pool.start(people["http://b"], "nb1")
        assert "http://b" in str(raised.value)
        assert raised.value.beanie_hint
    finally:
        await _close(runners, https)


def _config(**changes: Any) -> AdminConfig:
    values: dict[str, Any] = {
        "key": KEY,
        "notebook": NotebookMode.CONTAINER,
        "notebook_runner_token": RUNNER_TOKEN,
        "notebook_gateway_token": GATEWAY_TOKEN,
    }
    return AdminConfig(**{**values, **changes})


def test_a_list_of_runners_makes_a_pool() -> None:
    app = create_admin_app(
        _config(notebook_runners=("http://a:8400", "http://b:8400")),
        uri=server_dsn(),
    )
    pool = app.state.admin.notebooks._client
    assert isinstance(pool, RunnerPool)
    assert sorted(pool.addresses) == ["http://a:8400", "http://b:8400"]


def test_the_single_runner_is_a_list_of_one() -> None:
    app = create_admin_app(
        _config(notebook_runner="http://a:8400"), uri=server_dsn()
    )
    assert app.state.admin.notebooks._client.addresses == ["http://a:8400"]


@pytest.mark.parametrize(
    "changes,word",
    [
        (
            {"notebook_runner": "http://a", "notebook_runners": ("http://b",)},
            "notebook_runner",
        ),
        ({"notebook_runners": ("http://a", "http://a")}, "twice"),
        (
            {
                "notebook_runners": ("http://a", "http://b"),
                "notebook_runner_tokens": ("t" * 40,),
            },
            "notebook_runner_tokens",
        ),
        ({}, "notebook_runner"),
    ],
    ids=["both", "duplicate", "tokens-count", "none"],
)
def test_a_wrong_list_of_runners_is_refused_with_a_hint(
    changes: dict[str, Any], word: str
) -> None:
    with pytest.raises(AdminSettingsError) as caught:
        create_admin_app(_config(**changes), uri=server_dsn())
    assert word in str(caught.value)
    assert caught.value.beanie_hint


def test_the_config_file_key_notebook_runners_reaches_the_settings() -> None:
    ctx = click.Context(click.Command("admin"))
    ctx.meta[META_KEY] = {
        "notebook_runners": ["http://a:8400", "http://b:8400"]
    }
    settings = AdminSettings.from_context(ctx)
    assert settings.notebook_runners == ["http://a:8400", "http://b:8400"]
    assert (
        AdminSettings.from_context(
            click.Context(click.Command("admin"))
        ).notebook_runners
        is None
    )
