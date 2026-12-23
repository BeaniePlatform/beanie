"""
The strict seccomp profile of the notebook container.

It starts from the pinned default profile of Docker (`_moby_profile.py`) and
tightens three areas:

- `socket` and `socketpair` are filtered by an explicit allowlist of address
  families (`AF_UNIX`, `AF_INET`, `AF_INET6` for `socket`; `AF_UNIX` for
  `socketpair`). Every other family (including `AF_NETLINK`, `AF_CAN`,
  `AF_PACKET`, `AF_RDS`, `AF_TIPC`, `AF_UNSPEC`, `AF_ALG`, `AF_VSOCK`) is
  refused by the default action.
- `ptrace`, `process_vm_readv`, and `process_vm_writev` are removed.
- `socketcall` and every 32-bit sub-architecture (`x86`, `x32`, `ARM`, etc.)
  are removed so a 32-bit call cannot bypass the `socket` family filter.

What is not listed stays refused, as in the default profile of Docker. The
runner gives the text to the engine as `seccomp=<json>`; `check_spec` refuses
a container whose profile is any other text.
"""

from __future__ import annotations

import json
from typing import Any

from beanie.exceptions import ContainerError
from beanie.notebook._container._moby_profile import (
    MOBY_COMMIT,
    MOBY_PROFILE,
)

__all__ = [
    "ALLOWED_FAMILIES",
    "ALLOWED_SOCKETPAIR_FAMILIES",
    "CLOSED_CALLS",
    "MOBY_COMMIT",
    "base_profile",
    "strict_profile",
]

AF_UNIX = 1
AF_INET = 2
AF_INET6 = 10

ALLOWED_FAMILIES: tuple[int, ...] = (AF_UNIX, AF_INET, AF_INET6)
ALLOWED_SOCKETPAIR_FAMILIES: tuple[int, ...] = (AF_UNIX,)
CLOSED_CALLS: tuple[str, ...] = (
    "socketcall",
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
)


def base_profile() -> dict[str, Any]:
    """The pinned profile of Docker, as it is."""
    found: dict[str, Any] = json.loads(MOBY_PROFILE)
    return found


def _family_rules(
    syscall: str, families: tuple[int, ...]
) -> list[dict[str, Any]]:
    return [
        {
            "names": [syscall],
            "action": "SCMP_ACT_ALLOW",
            "args": [{"index": 0, "value": family, "op": "SCMP_CMP_EQ"}],
        }
        for family in families
    ]


def _make() -> str:
    profile = base_profile()
    kept: list[dict[str, Any]] = []
    saw_socket = False
    saw_socketpair = False
    removed_calls: set[str] = set()
    for rule in profile["syscalls"]:
        names = rule["names"]
        if names == ["socket"]:
            saw_socket = True
            continue
        if names == ["socketpair"]:
            saw_socketpair = True
            continue
        filtered = [n for n in names if n not in CLOSED_CALLS]
        if len(filtered) != len(names):
            removed_calls.update(n for n in names if n in CLOSED_CALLS)
            if not filtered:
                continue
            rule = {**rule, "names": filtered}
        kept.append(rule)
    if (
        not saw_socket
        or not saw_socketpair
        or removed_calls != set(CLOSED_CALLS)
    ):
        raise ContainerError(
            "the pinned profile of Docker has changed its sockets rules",
            "seccomp",
            hint="Read the new profile (commit " + MOBY_COMMIT + ") first.",
        )
    kept.extend(_family_rules("socket", ALLOWED_FAMILIES))
    kept.extend(_family_rules("socketpair", ALLOWED_SOCKETPAIR_FAMILIES))
    profile["syscalls"] = kept
    for entry in profile["archMap"]:
        entry["subArchitectures"] = []
    return json.dumps(profile, separators=(",", ":"))


_STRICT = _make()


def strict_profile() -> str:
    """The text of the strict profile (the same every time)."""
    return _STRICT
