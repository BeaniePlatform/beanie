"""Safe redirect path filtering, client address extraction, and IPv6 network throttling keys."""

import importlib
import inspect
import logging
from types import SimpleNamespace

import pytest

from beanie.auth import LoginThrottle
from beanie.auth._address import client_address, limit_key
from beanie.auth._web import safe_next

pytestmark = pytest.mark.unit

BAD_NEXT = [
    None,
    "",
    "orders",
    "//x",
    "/\\x",
    "/\t/x",
    "/\x00x",
    "/a\nb",
    "/a\x7f",
    "https://evil.example",
    "/" + "a" * 3000,
]


@pytest.mark.parametrize("given", BAD_NEXT)
def test_unsafe_next_values_fall_back_to_root(given: str | None) -> None:
    assert safe_next(given) == "/"
    assert safe_next(given, root="/admin") == "/admin/"


def test_safe_next_preserves_local_path_and_prepends_root() -> None:
    assert safe_next("/c/orders") == "/c/orders"
    assert safe_next("/c/orders", root="/admin") == "/admin/c/orders"


def test_client_address_reads_connection_host_and_ignores_forwarded_headers() -> (
    None
):
    conn = SimpleNamespace(client=SimpleNamespace(host="203.0.113.5", port=0))
    assert client_address(conn) == "203.0.113.5"
    assert client_address(SimpleNamespace(client=None)) is None

    proxied = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.2", port=0),
        headers={"x-forwarded-for": "198.51.100.9"},
    )
    assert client_address(proxied) == "10.0.0.2"


def test_locked_address_warns_once_about_proxy_options_and_name_lock_is_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    throttle = LoginThrottle(per_user=1000, per_address=3)
    with caplog.at_level(logging.WARNING, logger="beanie.auth"):
        for number in range(3):
            throttle.failed(f"user{number}", "10.0.0.2")
        assert throttle.wait("user9", "10.0.0.2") > 0
        assert throttle.wait("user8", "10.0.0.2") > 0
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    assert "10.0.0.2" in messages[0]
    assert "--proxy-headers" in messages[0]
    assert "--forwarded-allow-ips" in messages[0]

    caplog.clear()
    name_only = LoginThrottle(per_user=2, per_address=1000)
    with caplog.at_level(logging.WARNING, logger="beanie.auth"):
        name_only.failed("ann", "10.0.0.2")
        name_only.failed("ann", "10.0.0.2")
        assert name_only.wait("ann", "10.0.0.2") > 0
    assert caplog.records == []


@pytest.mark.parametrize(
    "module",
    [
        "fastapi._adapter",
        "fastapi._router",
        "fastapi._oauth",
        "starlette._backend",
        "starlette.oauth",
    ],
)
def test_no_adapter_reads_client_host_directly(module: str) -> None:
    source = inspect.getsource(
        importlib.import_module(f"beanie.auth.{module}")
    )
    assert "client.host" not in source


@pytest.mark.parametrize(
    "one, other",
    [
        ("::ffff:10.0.0.5", "10.0.0.5"),
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff"),
    ],
)
def test_limit_key_groups_same_network(one: str, other: str) -> None:
    assert limit_key(one) == limit_key(other)


def test_limit_key_separates_distinct_networks_and_throttles_ipv6_prefix() -> (
    None
):
    keys = {
        limit_key(host)
        for host in (
            "10.0.0.5",
            "10.0.0.6",
            "2001:db8:1:2::1",
            "2001:db8:1:3::1",
        )
    }
    assert len(keys) == 4
    assert limit_key("not an address") == "not an address"

    throttle = LoginThrottle(per_user=1000, per_address=3)
    for number in range(3):
        throttle.failed(f"user{number}", f"2001:db8:1:2::{number + 1}")
    assert throttle.wait("other", "2001:db8:1:2:aaaa::9") > 0
    assert throttle.wait("other", "2001:db8:1:3::9") == 0
