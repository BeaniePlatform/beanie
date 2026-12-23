"""Small helpers about network addresses, shared by the batteries."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable

HOST_HEADER = re.compile(
    r"(?:\[(?P<ip>[0-9a-f:.]+)\]|(?P<name>[^:\[\]]+))(?::\d*)?"
)


def hostname(value: str) -> str:
    """The host in a Host header, without the port; empty when the header is
    not a name or an address with an optional port (text after the closing
    bracket of an address makes it none). The one reading of the header, for
    the panel and the MCP server."""
    found = HOST_HEADER.fullmatch(value.strip().lower())
    return "" if found is None else found["ip"] or found["name"]


def has_repeated_host_or_origin(
    headers: Iterable[tuple[bytes, bytes]],
) -> bool:
    """Whether a request (its ASGI headers) has more than one `Host` or more
    than one `Origin` header: the server and a guard could read different
    ones, so both doors refuse such a request."""
    seen: set[bytes] = set()
    for name, _ in headers:
        if name in (b"host", b"origin"):
            if name in seen:
                return True
            seen.add(name)
    return False


def is_loopback(host: str | None) -> bool:
    """Whether `host` (a name or an address, no brackets) is this machine:
    `localhost` or an address that the standard library calls loopback (an
    IPv4 address mapped into IPv6 is read as the IPv4 address)."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def limit_key(address: str) -> str:
    """
    The address as the limits count it: an IPv4 address mapped into IPv6 is
    the IPv4 address, and an IPv6 address is its /64 network (one person
    holds a whole /64, so counting single addresses would give a stranger
    2**64 of them). Text that is no address stays as it is.
    """
    try:
        found = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address
    if isinstance(found, ipaddress.IPv6Address):
        if found.ipv4_mapped is not None:
            return str(found.ipv4_mapped)
        return str(ipaddress.ip_network(f"{found}/64", strict=False))
    return str(found)
