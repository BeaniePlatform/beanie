"""Feature tests for admin health and readiness probe endpoints without login."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlunsplit

import httpx2
import pytest

from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import KEY, AdminClient, open_admin_client
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature


async def test_ready_answers_without_a_key_when_the_database_answers(
    make_client: Callable[..., Any],
) -> None:
    client: AdminClient = await make_client(signed_in=False)
    response = await client.get("/ready")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert response.headers["cache-control"] == "no-store"


async def test_health_is_alive_and_has_no_cache(
    make_client: Callable[..., Any],
) -> None:
    client: AdminClient = await make_client(signed_in=False)
    response = await client.get("/health")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert response.headers["cache-control"] == "no-store"


async def test_ready_is_503_and_health_200_when_the_database_is_down() -> None:
    config = AdminConfig(key=KEY, connect_timeout_ms=300)
    # no such host: the connection fails before a socket is made
    async with open_admin_client(
        None,
        config=config,
        signed_in=False,
        uri=urlunsplit(
            ("mongodb", "beanie-no-such-host.invalid", "/probe", "", "")
        ),
    ) as client:
        ready = await client.get("/ready")
        health = await client.get("/health")
    assert (ready.status_code, ready.json()) == (
        503,
        {"status": "unavailable"},
    )
    assert (health.status_code, health.json()) == (200, {"status": "ok"})


async def test_ready_is_503_when_no_database_was_given() -> None:
    app = create_admin_app(AdminConfig(key=KEY))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    ) as client:
        response = await client.get("/ready")
    assert (response.status_code, response.json()) == (
        503,
        {"status": "unavailable"},
    )
