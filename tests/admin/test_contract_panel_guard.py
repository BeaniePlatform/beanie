"""Contract tests verifying every collection route is behind the panel guard and denied collections never leak."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import EMBEDDED_TOKEN, OWNER, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.contract

HIDDEN_VALUE = "SECRET-row-of-closed"

EXEMPT = {
    "/health": "open to everyone, says only ok",
    "/ready": "open to everyone, says only ok or unavailable",
    "/": "the list of collections, filtered by the role",
    "/database": "database-level inspection, per-collection and index tables filtered by the role",
    "/api/v1/status": "no data of a collection",
    "/query": "the query page, the role is checked on every read",
    "/query/save": "saves the text of a query",
    "/query/delete": "deletes a saved query",
    "/query/update": "updates documents of the collection named in the form, checked by the role",
    "/notebook": "notebooks run code the person writes",
    "/notebook/{notebook_id}": "a notebook",
    "/notebook/{notebook_id}/delete": "a notebook",
    "/notebook/{notebook_id}/cells": "a notebook",
    "/notebook/{notebook_id}/cells/{cell_id}/delete": "a notebook",
    "/notebook/{notebook_id}/cells/{cell_id}/code": "a notebook",
    "/notebook/{notebook_id}/cells/{cell_id}/run": "a notebook",
    "/notebook/{notebook_id}/output": "a notebook",
    "/notebook/{notebook_id}/stop": "a notebook",
    "/notebook/{notebook_id}/restart": "a notebook",
    "/notebook/{notebook_id}/export.ipynb": "a notebook",
    "/notebook/import": "a notebook file the person sends; the right, the token and the limits are checked before its body is read",
    "/jump": "the search box, lists only what the person can see",
    "/keys": "provider keys of the assistant",
    "/keys/add": "provider keys of the assistant",
    "/keys/delete": "provider keys of the assistant",
    "/assistant/panel": "the assistant",
    "/assistant/context": "the assistant",
    "/assistant/ask": "the assistant",
    "/assistant/decide": "the assistant",
    "/assistant/mode": "the assistant",
    "/assistant/new": "the assistant",
    "/assistant/drop": "the assistant",
    "/assistant/clear": "the assistant",
}


class ClosedRecord(Document):
    label: str

    class Settings:
        name = "closed"


class OpenRecord(Document):
    label: str

    class Settings:
        name = "open_ones"


@pytest.fixture
async def guarded_client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, ClosedRecord, OpenRecord)
    await scratch_db["closed"].insert_one({"label": HIDDEN_VALUE})
    await scratch_db["open_ones"].insert_one({"label": "fine"})
    return await make_embedded_client(
        models=[ClosedRecord, OpenRecord],
        person=Principal(
            name=OWNER,
            user_id=OWNER,
            roles=(
                AccessRole(
                    name="without-closed",
                    mode=Mode.FULL,
                    collections=Collections.ALL,
                    exclude=(Name("closed"),),
                    rights=frozenset(
                        {
                            Right.READ,
                            Right.QUERY,
                            Right.CREATE,
                            Right.EDIT,
                            Right.DELETE,
                            Right.EXPORT,
                        }
                    ),
                ),
            ),
        ),
    )


def _api_routes(app: FastAPI) -> list[APIRoute]:
    return [route for route in app.routes if isinstance(route, APIRoute)]


def _filled(path: str) -> str:
    path = path.replace("{collection}", "closed")
    return re.sub(r"\{[a-z_]+\}", "000000000000000000000001", path)


def test_every_collection_route_is_guarded_and_exempt_list_is_exact(
    guarded_client: SessionClient,
) -> None:
    panel = guarded_client.app
    guard = panel.state.panel_guard
    routes = _api_routes(panel)

    open_routes = [
        route.path
        for route in routes
        if "{collection}" in route.path
        and guard not in [d.call for d in route.dependant.dependencies]
    ]
    assert open_routes == []

    unknown = sorted(
        {
            route.path
            for route in routes
            if "{collection}" not in route.path and route.path not in EXEMPT
        }
    )
    assert unknown == []

    paths = {route.path for route in routes}
    assert sorted(set(EXEMPT) - paths) == []


async def test_denied_collection_is_refused_on_every_route_and_hidden_in_nav(
    guarded_client: SessionClient,
) -> None:
    asked = 0
    for route in _api_routes(guarded_client.app):
        if "{collection}" not in route.path:
            continue
        for method in sorted(route.methods or ()):
            if method == "HEAD":
                continue
            asked += 1
            response = await guarded_client.request(
                method, _filled(route.path), headers=EMBEDDED_TOKEN
            )
            if route.path.endswith("/peek"):
                assert response.status_code == 200, route.path
                assert "cannot be shown" in response.text
            else:
                assert response.status_code == 404, (method, route.path)
            assert HIDDEN_VALUE not in response.text, (method, route.path)
    assert asked >= 25

    page = (await guarded_client.get("/")).text
    assert 'href="/c/open_ones"' in page
    assert 'href="/c/closed"' not in page
    assert (await guarded_client.get("/c/open_ones")).status_code == 200
    assert (await guarded_client.get("/c/nothing_here")).status_code == 404
