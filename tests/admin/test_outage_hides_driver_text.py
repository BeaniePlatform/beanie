"""While the database cannot be reached, a page says that and nothing more:
no host name, port, topology, error class or timeout of the driver (audit
S6-014; the docs of the panel promise 'None of them shows the raw error of
the driver'). The anonymous login is the case that matters most: it needs
only the public token that GET /login prints."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import pytest
from bson import ObjectId

from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

DRIVER_WORDS = (
    "ping failed",
    "Topology",
    "ServerDescription",
    "timeoutMS",
    "Errno",
    "AutoReconnect",
    "ServerSelectionTimeout",
    "PyMongoError",
    "ExternalError",
    "Connect call failed",
)


def _assert_no_driver_text(text: str, dsn: str, *, anonymous: bool) -> None:
    url = urlsplit(dsn)
    assert "cannot be reached" in text
    if anonymous:
        # a signed-in page shows the database chip; a visitor sees no address
        assert f"{url.hostname}:{url.port}" not in text
        assert str(url.port) not in text
    for word in DRIVER_WORDS:
        assert word not in text, f"the page shows the driver text {word!r}"


@pytest.mark.parametrize(
    "path",
    ["/", "/c/orders", f"/c/orders/d/{ObjectId('6b2a139d0a4f2429afdf0083')}"],
)
async def test_a_signed_in_outage_page_shows_no_text_of_the_driver(
    make_client: Callable[..., Any], path: str
) -> None:
    dsn = closed_dsn("unreachable", timeout_ms=100)
    client = await make_client(uri=dsn)
    reply = await client.get(path)
    _assert_no_driver_text(reply.text, dsn, anonymous=False)


async def test_the_anonymous_login_shows_no_text_of_the_driver(
    make_client: Callable[..., Any],
) -> None:
    dsn = closed_dsn("unreachable", timeout_ms=100)
    config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    client = await make_client(config, signed_in=False, uri=dsn)
    reply = await client.post(
        "/login",
        data={"username": "ann", "password": "a long password"},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert reply.status_code == 503
    _assert_no_driver_text(reply.text, dsn, anonymous=True)


async def test_the_driver_text_goes_to_the_log_once_not_on_every_request(
    make_client: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    dsn = closed_dsn("unreachable", timeout_ms=100)
    client = await make_client(uri=dsn)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        await client.get("/c/orders")
        await client.get("/c/orders")
    said = [
        r.getMessage()
        for r in caplog.records
        if "cannot be reached" in r.getMessage()
    ]
    assert len(said) == 1
    assert "ping failed" in said[0]


async def test_the_log_line_has_no_password_of_the_connection_string(
    make_client: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    dsn = closed_dsn("unreachable", timeout_ms=100).replace(
        "://", "://ann:s3cretpw@"
    )
    client = await make_client(uri=dsn)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        await client.get("/c/orders")
    said = [
        r.getMessage()
        for r in caplog.records
        if "cannot be reached" in r.getMessage()
    ]
    assert len(said) == 1
    assert "s3cretpw" not in said[0]
    assert "ann:" not in said[0]
