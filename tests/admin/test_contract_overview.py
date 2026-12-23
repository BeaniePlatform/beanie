"""Contract tests for the admin panel overview: start key, login, host, CSRF, Origin, security headers, and probes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY, SERVER_SECRET
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.contract

CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


def bare(
    app: Any, host: str = LOCALHOST, **headers: str
) -> httpx2.AsyncClient:
    """A client of the panel that carries nothing: no key, no session."""
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Host": host, **headers},
    )


# ------------------------------------------------------------ the local mode


async def test_OVR_OK_01_the_start_address_with_the_key_opens_the_panel(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    async with bare(local.app) as client:
        response = await client.get("/", params={"key": KEY})
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert f"beanie_admin_0={KEY}" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie


async def test_OVR_NO_01_without_the_key_the_local_panel_is_closed(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    async with bare(local.app) as client:
        response = await client.get("/")
    assert response.status_code == 401
    assert "Open the address printed at start" in response.text


async def test_OVR_NO_02_a_host_name_that_is_not_allowed_is_refused(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    async with bare(
        local.app, host="evil.example", Cookie=f"beanie_admin_0={KEY}"
    ) as client:
        response = await client.get("/")
    assert response.status_code == 421
    assert "this host name is not allowed" in response.text


async def test_OVR_NO_03_a_change_without_the_csrf_token_is_refused(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    response = await local.post("/logout", data={})
    assert response.status_code == 403
    assert "the CSRF token is missing or wrong" in response.text


async def test_OVR_NO_04_a_cross_origin_change_is_refused(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    local.headers["x-csrf-token"] = "wrong"
    response = await local.post(
        "/logout", data={}, headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403
    assert "cross-origin requests are not allowed" in response.text


async def test_OVR_OK_02_a_read_does_not_need_the_csrf_token(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    response = await local.get("/", headers={"Origin": "http://evil.example"})
    assert response.status_code == 200


# ----------------------------------------------------------- the server mode


async def test_OVR_OK_03_a_person_who_is_not_logged_in_is_sent_to_the_login(
    make_client: Callable[..., Any],
) -> None:
    server = await make_client(CONFIG, signed_in=False)
    for path in ("/", "/admin/roles", "/admin/users"):
        response = await server.get(path)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/login?next=")


async def test_OVR_NO_05_a_change_without_a_login_is_401(
    make_client: Callable[..., Any],
) -> None:
    server = await make_client(CONFIG, signed_in=False)
    response = await server.post("/admin/roles/add", data={})
    assert response.status_code == 401
    assert response.json() == {"error": "log in first"}


# ------------------------------------------------------------ every answer


async def test_OVR_OK_04_every_answer_carries_the_headers_of_a_closed_page(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    response = await local.get("/")
    headers = response.headers
    assert headers["content-security-policy"].startswith("default-src 'self'")
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-content-type-options"] == "nosniff"


async def test_OVR_OK_05_the_probes_need_no_login(
    make_client: Callable[..., Any],
) -> None:
    server = await make_client(CONFIG, signed_in=False)
    health = await server.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert health.headers["cache-control"] == "no-store"
    ready = await server.get("/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/nosuch", "/c/nosuch/d/x"])
async def test_OVR_NO_06_an_unknown_address_is_a_404(
    make_client: Callable[..., Any], path: str
) -> None:
    local = await make_client()
    assert (await local.get(path)).status_code == 404


async def test_OVR_NO_07_the_service_collection_is_hidden(
    make_client: Callable[..., Any],
) -> None:
    local = await make_client()
    response = await local.get("/c/_beanie_admin")
    assert response.status_code == 404
