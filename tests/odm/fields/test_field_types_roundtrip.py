from datetime import timedelta
from decimal import Decimal
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import Path

import pytest
from pydantic import SecretBytes, SecretStr

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class NetworkProfile(Document):
    token_bytes: SecretBytes
    token_text: SecretStr
    ipv4_address: IPv4Address
    ipv4_interface: IPv4Interface
    ipv4_network: IPv4Network
    ipv6_address: IPv6Address
    ipv6_interface: IPv6Interface
    ipv6_network: IPv6Network
    timeout: timedelta
    config_path: Path
    balance: Decimal
    tags: set[str]
    version_pair: tuple[int, str]


async def test_stdlib_and_pydantic_field_types_roundtrip() -> None:
    high_precision = Decimal("3.14") + Decimal("1e-18")

    from_raw = NetworkProfile.model_validate(
        {
            "token_bytes": b"alpha-secret",
            "token_text": "secret-one",
            "ipv4_address": "192.0.2.10",
            "ipv4_interface": "192.0.2.10/24",
            "ipv4_network": "192.0.2.0/24",
            "ipv6_address": "2001:db8::1",
            "ipv6_interface": "2001:db8::1/64",
            "ipv6_network": "2001:db8::/64",
            "timeout": 90,
            "config_path": "/etc/app/settings.toml",
            "balance": "123.456",
            "tags": ["edge", "core"],
            "version_pair": [2, "beta"],
        }
    )
    from_typed = NetworkProfile(
        token_bytes=SecretBytes(b"beta-secret"),
        token_text=SecretStr("secret-two"),
        ipv4_address=IPv4Address("198.51.100.20"),
        ipv4_interface=IPv4Interface("198.51.100.20/24"),
        ipv4_network=IPv4Network("198.51.100.0/24"),
        ipv6_address=IPv6Address("2001:db8::2"),
        ipv6_interface=IPv6Interface("2001:db8::2/64"),
        ipv6_network=IPv6Network("2001:db8::/64"),
        timeout=timedelta(hours=2, minutes=15),
        config_path=Path("/var/lib/app/state.json"),
        balance=high_precision,
        tags={"primary", "standby"},
        version_pair=(3, "stable"),
    )

    async with init(NetworkProfile):
        saved_raw = await from_raw.insert()
        saved_typed = await from_typed.insert()

        loaded_raw = await NetworkProfile.get(saved_raw.id)
        loaded_typed = await NetworkProfile.get(saved_typed.id)

    assert loaded_raw is not None
    assert isinstance(loaded_raw.token_bytes, SecretBytes)
    assert loaded_raw.token_bytes.get_secret_value() == b"alpha-secret"
    assert isinstance(loaded_raw.token_text, SecretStr)
    assert loaded_raw.token_text.get_secret_value() == "secret-one"
    assert isinstance(loaded_raw.ipv4_address, IPv4Address)
    assert loaded_raw.ipv4_address == IPv4Address("192.0.2.10")
    assert isinstance(loaded_raw.ipv4_interface, IPv4Interface)
    assert loaded_raw.ipv4_interface == IPv4Interface("192.0.2.10/24")
    assert isinstance(loaded_raw.ipv4_network, IPv4Network)
    assert loaded_raw.ipv4_network == IPv4Network("192.0.2.0/24")
    assert isinstance(loaded_raw.ipv6_address, IPv6Address)
    assert loaded_raw.ipv6_address == IPv6Address("2001:db8::1")
    assert isinstance(loaded_raw.ipv6_interface, IPv6Interface)
    assert loaded_raw.ipv6_interface == IPv6Interface("2001:db8::1/64")
    assert isinstance(loaded_raw.ipv6_network, IPv6Network)
    assert loaded_raw.ipv6_network == IPv6Network("2001:db8::/64")
    assert isinstance(loaded_raw.timeout, timedelta)
    assert loaded_raw.timeout == timedelta(seconds=90)
    assert isinstance(loaded_raw.config_path, Path)
    assert loaded_raw.config_path == Path("/etc/app/settings.toml")
    assert isinstance(loaded_raw.balance, Decimal)
    assert loaded_raw.balance == Decimal("123.456")
    assert isinstance(loaded_raw.tags, set)
    assert loaded_raw.tags == {"edge", "core"}
    assert isinstance(loaded_raw.version_pair, tuple)
    assert loaded_raw.version_pair == (2, "beta")

    assert loaded_typed is not None
    assert isinstance(loaded_typed.token_bytes, SecretBytes)
    assert loaded_typed.token_bytes.get_secret_value() == b"beta-secret"
    assert isinstance(loaded_typed.token_text, SecretStr)
    assert loaded_typed.token_text.get_secret_value() == "secret-two"
    assert isinstance(loaded_typed.ipv4_address, IPv4Address)
    assert loaded_typed.ipv4_address == IPv4Address("198.51.100.20")
    assert isinstance(loaded_typed.ipv4_interface, IPv4Interface)
    assert loaded_typed.ipv4_interface == IPv4Interface("198.51.100.20/24")
    assert isinstance(loaded_typed.ipv4_network, IPv4Network)
    assert loaded_typed.ipv4_network == IPv4Network("198.51.100.0/24")
    assert isinstance(loaded_typed.ipv6_address, IPv6Address)
    assert loaded_typed.ipv6_address == IPv6Address("2001:db8::2")
    assert isinstance(loaded_typed.ipv6_interface, IPv6Interface)
    assert loaded_typed.ipv6_interface == IPv6Interface("2001:db8::2/64")
    assert isinstance(loaded_typed.ipv6_network, IPv6Network)
    assert loaded_typed.ipv6_network == IPv6Network("2001:db8::/64")
    assert isinstance(loaded_typed.timeout, timedelta)
    assert loaded_typed.timeout == timedelta(hours=2, minutes=15)
    assert isinstance(loaded_typed.config_path, Path)
    assert loaded_typed.config_path == Path("/var/lib/app/state.json")
    assert isinstance(loaded_typed.balance, Decimal)
    assert loaded_typed.balance == high_precision
    assert isinstance(loaded_typed.tags, set)
    assert loaded_typed.tags == {"primary", "standby"}
    assert isinstance(loaded_typed.version_pair, tuple)
    assert loaded_typed.version_pair == (3, "stable")
