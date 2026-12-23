"""Unit tests for admin error hints, strict input parsing, secret redaction, and field stats helpers."""

from __future__ import annotations

import asyncio
import decimal
from typing import Any
from urllib.parse import urlunsplit

import pytest
from bson import Decimal128, ObjectId
from pydantic import ValidationError
from pymongo import AsyncMongoClient, MongoClient

from beanie._numbers import number_of
from beanie.exceptions import (
    AccessError,
    AnalysisError,
    FilterError,
)
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access import Principal
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._analysis import parse_steps
from beanie.platform.admin._app import AdminConfig, AdminState
from beanie.platform.admin._browse import parse_condition, parse_query
from beanie.platform.admin._security import Protection
from beanie.platform.admin._shell import hostport
from tests.support.admin import KEY, LOCAL_COOKIE
from tests.support.database import server_dsn, unique_database_name
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.unit


class _OkApp:
    async def __call__(
        self, scope: dict[str, Any], receive: Any, send: Any
    ) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})


async def _ask_status(app: Any, *, headers: list[tuple[bytes, bytes]]) -> int:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", LOCALHOST.encode()), *headers],
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    return int(start["status"])


# -------------------------------------------------------------- error hints


def test_the_hint_of_a_filter_that_is_not_json_object_is_in_the_page_text() -> (
    None
):
    _, _, _, problem = parse_query(None, [], "[1, 2]", None)
    assert problem is not None
    assert "a filter is a JSON object" in problem
    assert 'for example {"status": "open"}' in problem


def test_a_condition_hint_names_the_real_syntax() -> None:
    with pytest.raises(FilterError) as found:
        parse_condition("price")
    assert found.value.beanie_hint is not None
    assert "price|above|10" in found.value.beanie_hint


def test_a_step_hint_names_the_real_syntax() -> None:
    with pytest.raises(AnalysisError) as found:
        parse_steps(["sort|"], 100)
    assert found.value.beanie_hint is not None
    assert "sort|price|desc" in found.value.beanie_hint


# -------------------------------------------- strict ASCII digit parsing


@pytest.mark.parametrize("declared", ["²", "٣", "1" * 40, "-1", ""])
async def test_a_length_that_is_not_a_plain_number_is_413(
    declared: str,
) -> None:
    app = Protection(_OkApp(), KEY, limits=NotebookLimits())
    status = await _ask_status(
        app,
        headers=[
            (b"cookie", f"{LOCAL_COOKIE}={KEY}".encode()),
            (b"content-length", declared.encode("utf-8")),
        ],
    )
    assert status == 413


# ------------------------------------------------ Principal & AdminConfig mode


def test_invalid_principal_is_refused_when_created() -> None:
    with pytest.raises(ValidationError, match="name"):
        Principal.model_validate({"name": ObjectId()})

    cases: tuple[tuple[dict[str, Any], str, str], ...] = (
        (
            {"name": ""},
            "not empty",
            'Principal(name="ann")',
        ),
        (
            {"name": "   "},
            "not empty",
            'Principal(name="ann")',
        ),
        (
            {"name": "bob", "session": ""},
            "session of Principal 'bob' is a text that is not empty",
            "leave session out",
        ),
        (
            {"name": "bob", "session": "   "},
            "session of Principal 'bob' is a text that is not empty",
            "leave session out",
        ),
    )
    for kwargs, message_part, hint_part in cases:
        with pytest.raises(AccessError, match=message_part) as caught:
            Principal(**kwargs)
        assert caught.value.beanie_hint is not None
        assert hint_part in caught.value.beanie_hint


def test_valid_principal_is_created() -> None:
    assert Principal(name="bob").name == "bob"
    assert Principal(name="bob", session="site-1").session == "site-1"


# ----------------------------------------- hostport credential edge cases


def _uri(netloc: str, path: str = "/db", scheme: str = "mongodb") -> str:
    return urlunsplit((scheme, netloc, path, "", ""))


@pytest.mark.parametrize(
    "uri",
    [
        _uri("user:pa", "/ss@h1/db"),
        urlunsplit(("mongodb", "user:pa", "", "ss@h1/db", "")),
        _uri("user:pass", ""),
    ],
)
def test_a_login_is_never_taken_for_a_host(uri: str) -> None:
    assert hostport(uri) is None


@pytest.mark.parametrize(
    "uri",
    [
        _uri("user:12", "/ss@h1/db"),
        urlunsplit(("mongodb", "user:12", "", "x@h1/db", "")),
        _uri("user:12", "/ss@cluster.example.net/db", scheme="mongodb+srv"),
        _uri(
            f"cluster.example.net:{MongoClient.PORT}",
            "/db",
            scheme="mongodb+srv",
        ),
    ],
)
def test_a_password_that_looks_like_a_port_is_never_shown(uri: str) -> None:
    assert hostport(uri) is None


# --------------------------------------------- secret redaction in repr


SECRET_URI = _uri("u:PWDX@h", "/db")
SECRETS = {
    "key": "KEYVAL123",
    "secret": "SECRETVAL456",
    "notebook_runner_token": "RT789",
    "notebook_gateway_token": "GT000",
    "notebook_uri": SECRET_URI,
}


def test_the_settings_do_not_print_their_secrets() -> None:
    text = repr(AdminConfig(**SECRETS))
    for value in ("KEYVAL123", "SECRETVAL456", "RT789", "GT000", "PWDX"):
        assert value not in text
    assert "Beanie admin" in text


def test_the_state_does_not_print_the_password_or_the_secrets() -> None:
    state = AdminState(config=AdminConfig(**SECRETS), uri=SECRET_URI)
    text = repr(state)
    for value in ("KEYVAL123", "SECRETVAL456", "RT789", "GT000", "PWDX"):
        assert value not in text


# ------------------------------------- chart numbers & server_version cache


def test_a_decimal_is_a_number_for_a_chart_and_a_bool_is_not() -> None:
    assert number_of(Decimal128("2.50")) == 2.5
    assert number_of(decimal.Decimal("1.5")) == 1.5
    assert number_of(3) == 3.0
    assert number_of(True) is None
    assert number_of("3") is None


async def test_the_version_of_the_server_is_asked_once_per_service() -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    db = client[unique_database_name("version_cache")]
    try:
        service = DataService(db, Policy(), models={})
        first = await service.server_version()
        assert len(first) == 3
        assert all(isinstance(part, int) for part in first)
    finally:
        await client.close()
    # Second call must return the cached version without hitting the closed client.
    second = await service.server_version()
    assert second == first
