"""Unit tests verifying notebook privacy: owner-scoped lookup and route isolation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI, Request

from beanie.platform.admin import _notebook_pages
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)
from beanie.platform.admin._notebooks import Notebooks
from tests.support.database import server_dsn

pytestmark = pytest.mark.unit

IMPORT_ROUTE = "/notebook/import"


def _routes() -> list[Any]:
    app = FastAPI()
    _notebook_pages.add_notebook_routes(
        app, SimpleNamespace(), lambda *a, **k: None, "server"
    )
    return [r for r in app.routes if getattr(r, "path", "").startswith("/n")]


def test_there_are_notebook_routes_to_scan() -> None:
    paths = {r.path for r in _routes()}
    assert "/notebook/{notebook_id}/cells/{cell_id}/run" in paths
    notebook_routes = [r for r in _routes() if "{notebook_id}" in r.path]
    assert len(notebook_routes) >= 8


def test_the_one_route_that_imports_is_a_post_and_no_other_takes_a_file() -> (
    None
):
    importing = [
        r
        for r in _routes()
        if "import" in r.path.lower() or "upload" in r.path.lower()
    ]
    assert [r.path for r in importing] == [IMPORT_ROUTE]
    assert importing[0].methods == {"POST"}


def test_the_table_hands_out_a_notebook_only_to_its_owner() -> None:
    books = Notebooks(server_dsn(), None, [])
    book = books.create("alice")
    assert books.find("alice", book.id) is book
    assert books.find("bob", book.id) is None
    assert books.of("bob") == []


async def test_another_person_cannot_delete_a_notebook_of_the_owner() -> None:
    books = Notebooks(server_dsn(), None, [])
    book = books.create("alice")
    await books.delete("bob", book.id)
    assert books.find("alice", book.id) is book


async def test_container_notebooks_isolate_lookup_listing_and_delete_by_owner() -> (
    None
):
    class StubClient:
        async def stop(
            self, session: str, owner: str, reason: str = "stop"
        ) -> None:
            await asyncio.sleep(0)

    gateway = NotebookGateway(SimpleNamespace(journal=None), "g" * 40)
    books = ContainerNotebooks(StubClient(), gateway)
    book = books.create("alice")
    assert books.find("alice", book.id) is book
    assert books.find("bob", book.id) is None
    assert books.of("alice") == [book]
    assert books.of("bob") == []
    await books.delete("bob", book.id)
    assert books.find("alice", book.id) is book
    await books.delete("alice", book.id)
    assert books.find("alice", book.id) is None


async def test_notebook_routes_refuse_access_and_mutations_from_another_owner() -> (
    None
):
    books = Notebooks(server_dsn(), None, [])
    alice_book = books.create("alice", "Alice Private")
    cell_id = alice_book.cells[0].id

    app = FastAPI()

    @app.middleware("http")
    async def attach_owner(request: Request, call_next: Any) -> Any:
        from beanie.platform.access import Principal

        who = request.headers.get("x-test-owner", "alice")
        request.scope["beanie_principal"] = Principal(name=who)
        return await call_next(request)

    async def _no_accounts() -> Any:
        from beanie.exceptions import AccessError

        await asyncio.sleep(0)
        raise AccessError("no accounts", hint="Test stub.")

    state = SimpleNamespace(
        notebooks=books,
        notebook_off=None,
        notebook_mode="local",
        notebook_limits=books._limits,
        journal=None,
        accounts=_no_accounts,
        _policy=lambda identity: None,
    )

    async def render(
        request: Request,
        template: str,
        *,
        status: int = 200,
        **context: Any,
    ) -> Any:
        from starlette.responses import PlainTextResponse

        await asyncio.sleep(0)
        nb = context.get("nb")
        title = nb.title if nb is not None else ""
        return PlainTextResponse(f"{template}:{title}", status_code=status)

    _notebook_pages.add_notebook_routes(app, state, render, "server")

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        alice_get = await client.get(
            f"/notebook/{alice_book.id}", headers={"x-test-owner": "alice"}
        )
        assert alice_get.status_code == 200
        assert "Alice Private" in alice_get.text

        bob = {"x-test-owner": "bob"}
        assert (
            await client.get(f"/notebook/{alice_book.id}", headers=bob)
        ).status_code == 404
        assert (
            await client.post(f"/notebook/{alice_book.id}/delete", headers=bob)
        ).status_code == 404
        assert (
            await client.post(
                f"/notebook/{alice_book.id}/restart", headers=bob
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/notebook/{alice_book.id}/cells/{cell_id}/run",
                data={"code": "1 + 1"},
                headers=bob,
            )
        ).status_code == 404
        assert books.find("alice", alice_book.id) is alice_book
