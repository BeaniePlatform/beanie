"""Unit tests for notebook login privilege checks (`login_problem` and `check_login`)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie.notebook._container.login import (
    check_login as check_login_with,
)
from beanie.notebook._container.login import login_problem
from beanie.platform.admin import _notebooks as notebooks
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.unit


def _reply(
    *privileges: tuple[dict[str, Any], list[str]], users: bool = True
) -> dict[str, Any]:
    return {
        "authInfo": {
            "authenticatedUsers": (
                [{"user": "nb", "db": "admin"}] if users else []
            ),
            "authenticatedUserPrivileges": [
                {"resource": resource, "actions": actions}
                for resource, actions in privileges
            ],
        }
    }


READ: tuple[dict[str, Any], list[str]] = (
    {"db": "shop", "collection": ""},
    ["find", "listCollections", "listIndexes"],
)


def test_a_read_login_is_fine() -> None:
    assert login_problem(_reply(READ)) is None


def test_an_unauthenticated_connection_is_refused() -> None:
    text = login_problem(_reply(READ, users=False))
    assert text is not None
    assert "not authenticated" in text


@pytest.mark.parametrize(
    "action",
    [
        "insert",
        "update",
        "remove",
        "dropCollection",
        "createIndex",
        "createUser",
    ],
)
def test_a_write_action_is_named(action: str) -> None:
    text = login_problem(
        _reply(
            READ, ({"db": "shop", "collection": "orders"}, ["find", action])
        )
    )
    assert text is not None
    assert action in text
    assert "shop.orders" in text


def test_a_login_for_any_resource_is_refused() -> None:
    text = login_problem(_reply(({"anyResource": True}, ["find"])))
    assert text is not None
    assert "every resource" in text


def test_a_login_that_reads_system_collections_is_refused() -> None:
    text = login_problem(
        _reply(({"db": "shop", "collection": "system.users"}, ["find"]))
    )
    assert text is not None
    assert "system" in text


def test_a_login_on_the_admin_database_is_refused() -> None:
    text = login_problem(_reply(({"db": "admin", "collection": ""}, ["find"])))
    assert text is not None
    assert "admin database" in text


def test_a_write_action_on_no_named_resource_is_still_named() -> None:
    text = login_problem(_reply(({}, ["insert"])))
    assert text is not None
    assert "a resource" in text


def test_a_reply_without_privileges_is_refused() -> None:
    empty = login_problem({})
    assert empty is not None
    assert "not authenticated" in empty
    bad_info = login_problem({"authInfo": "x"})
    assert bad_info is not None
    assert "not authenticated" in bad_info
    no_privs = login_problem(
        {"authInfo": {"authenticatedUsers": [{"user": "nb"}]}}
    )
    assert no_privs is not None
    assert "did not list any privileges" in no_privs


async def test_check_login_asks_the_server_with_the_given_login() -> None:
    seen: dict[str, Any] = {}
    uri = closed_dsn("shop").replace("://", "://nb:pw@", 1)

    class Admin:
        async def command(self, command: dict[str, Any]) -> dict[str, Any]:
            seen["command"] = command
            return _reply(READ)

    class Client:
        def __init__(self, target_uri: str, **options: Any) -> None:
            seen["uri"] = target_uri
            self.admin = Admin()

        async def close(self) -> None:
            seen["closed"] = True

    assert await check_login_with(uri, Client) is None
    assert seen["uri"] == uri
    assert seen["command"] == {"connectionStatus": 1, "showPrivileges": True}
    assert seen["closed"] is True


async def test_check_login_says_when_the_server_cannot_be_asked() -> None:
    unreachable = closed_dsn("shop", timeout_ms=200).replace(
        "://", "://nb:secretpw@", 1
    )
    text = await notebooks.check_login(unreachable)
    assert text is not None
    assert "could not be checked" in text
    assert "secretpw" not in text
