"""
The table of renamed, moved and removed public names. The old-name shims that
warn at run time read it. The data is `_renames.json`, so a change needs no
code.

Each entry says where a name lived (`old_module`, `old_name`) and what became
of it: `kind` "move" (the new place and name), or "removed" (a `hint` that
says what to use). `since` is the first release that warns and `date` the day of that
release (set when it is published). An old name is removed no earlier than
three releases and three months after that.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

from beanie.exceptions import UsageError

KINDS = ("move", "removed")


@dataclass(frozen=True, slots=True)
class Rename:
    kind: str
    old_module: str
    old_name: str
    since: str
    date: str | None = None
    new_module: str | None = None
    new_name: str | None = None
    hint: str | None = None

    @property
    def old(self) -> str:
        return f"{self.old_module}.{self.old_name}"

    @property
    def new(self) -> str | None:
        if self.new_module is None:
            return None
        return f"{self.new_module}.{self.new_name}"


def _entry(raw: dict[str, Any], index: int) -> Rename:
    kind = raw.get("kind")
    if kind not in KINDS:
        raise UsageError(
            f"_renames.json entry {index}: unknown kind {kind!r}",
            hint='Write "move", "removed" or "rename" as the kind of the entry.',
        )
    for key in ("old_module", "old_name", "since"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise UsageError(
                f"_renames.json entry {index}: {key} is missing",
                hint="Add the missing key to the entry of _renames.json.",
            )
    if kind == "move" and not (raw.get("new_module") and raw.get("new_name")):
        raise UsageError(
            f"_renames.json entry {index}: a move needs new_module and "
            "new_name",
            hint='A "move" entry needs "new_module" and "new_name".',
        )
    if kind == "removed" and not raw.get("hint"):
        raise UsageError(
            f"_renames.json entry {index}: removed needs a hint",
            hint='Add a "hint" with the replacement to the "removed" entry.',
        )
    known = set(Rename.__dataclass_fields__)
    extra = set(raw) - known
    if extra:
        raise UsageError(
            f"_renames.json entry {index}: unknown keys {sorted(extra)}",
            hint="Remove the keys that the text lists from the entry.",
        )
    return Rename(**raw)


@lru_cache(maxsize=1)
def load() -> tuple[Rename, ...]:
    """Every entry of `_renames.json`, checked, in file order."""
    text = (
        resources.files("beanie").joinpath("_renames.json").read_text("utf-8")
    )
    data = json.loads(text)
    if data.get("version") != 1:
        raise UsageError(
            "_renames.json has an unknown version",
            hint='Set "version" to 1, the version this code reads.',
        )
    entries = tuple(
        _entry(raw, index) for index, raw in enumerate(data["entries"])
    )
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        key = (entry.old_module, entry.old_name)
        if key in seen:
            raise UsageError(
                f"_renames.json lists {entry.old} twice",
                hint="Keep one entry for each old name.",
            )
        seen.add(key)
    return entries


@lru_cache(maxsize=1)
def by_old() -> dict[tuple[str, str], Rename]:
    """The entries by `(old_module, old_name)`."""
    return {(e.old_module, e.old_name): e for e in load()}
