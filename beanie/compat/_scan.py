"""The read side of `beanie.compat`: what a collection holds under the old
and the new names of the service keys."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.settings.config import nearest_declared_settings
from beanie._odm.stored_keys import STORED_KEYS, StoredKey, StoredKeyRow
from beanie.exceptions import MigrationError
from beanie.platform.introspection._spec import collection_name

if TYPE_CHECKING:
    from beanie.documents import Document

# the keys that 2.x stored and 3.0 moved: the class key did not change
_MOVED = (StoredKey.REVISION, StoredKey.DELETED)
# the setting that says a class uses the key
_USED_BY = {
    StoredKey.REVISION: "use_revision",
    StoredKey.DELETED: "use_soft_delete",
}

Mode = Literal["kept", "ok", "upgrade", "conflict"]


@dataclass(frozen=True, slots=True)
class KeyReport:
    """One service key of one collection: the 2.x name, the name the classes
    of the collection store it under now, and the rows under each."""

    key: str
    old: str
    new: str
    old_rows: int
    new_rows: int
    both_rows: int

    @property
    def mode(self) -> Mode:
        """`kept`: the classes store it under the 2.x name; `conflict`: rows
        with both names; `upgrade`: rows under the old name only; `ok`."""
        if self.old == self.new:
            return "kept"
        if self.both_rows:
            return "conflict"
        return "upgrade" if self.old_rows else "ok"


@dataclass(frozen=True, slots=True)
class CollectionReport:
    collection: str
    classes: tuple[str, ...]
    keys: tuple[KeyReport, ...]

    @property
    def mode(self) -> Mode:
        modes = {report.mode for report in self.keys}
        if "conflict" in modes:
            return "conflict"
        if "upgrade" in modes:
            return "upgrade"
        return "kept" if modes == {"kept"} else "ok"


@dataclass(frozen=True, slots=True)
class CompatReport:
    collections: dict[str, CollectionReport] = field(default_factory=dict)

    @property
    def conflicts(self) -> list[tuple[str, KeyReport]]:
        return [
            (name, key)
            for name, report in self.collections.items()
            for key in report.keys
            if key.mode == "conflict"
        ]

    @property
    def compatible(self) -> bool:
        """No collection has rows that wait for the upgrade or hold both
        names of a key."""
        return all(
            report.mode in ("ok", "kept")
            for report in self.collections.values()
        )


def _setting(cls: type, name: str) -> Any:
    return nearest_declared_settings(cls).get(name)


def _row(key: StoredKey) -> StoredKeyRow:
    return next(row for row in STORED_KEYS if row.key == key)


def _new_name(cls: type, row: StoredKeyRow, v2_compatibility: bool) -> str:
    declared = _setting(cls, row.setting)
    if isinstance(declared, str) and declared:
        return declared
    return row.v2 if v2_compatibility else row.default


def key_pairs(
    models: Iterable[type[Document]], v2_compatibility: bool = False
) -> dict[str, tuple[list[str], list[tuple[StoredKey, str, str]]]]:
    """For each collection: its class names and the keys that its classes
    use as `(key, old name, new name)`. A key two classes of a collection
    name differently is listed once for each name."""
    found: dict[str, tuple[list[str], list[tuple[StoredKey, str, str]]]] = {}
    for model in models:
        collection = collection_name(model)
        classes, pairs = found.setdefault(collection, ([], []))
        if model.__name__ not in classes:
            classes.append(model.__name__)
        for key in _MOVED:
            if not _setting(model, _USED_BY[key]):
                continue
            row = _row(key)
            pair = (key, row.v2, _new_name(model, row, v2_compatibility))
            clash = next((p for p in pairs if p[0] == key and p != pair), None)
            if clash is not None:
                raise MigrationError(
                    f"the classes of the collection '{collection}' store "
                    f"the {key.value} key under two names ({clash[2]!r} and "
                    f"{pair[2]!r}): rows cannot be moved by the key alone",
                    hint="Give every class of the collection the same "
                    f"{_row(key).setting}; init_beanie refuses this too.",
                )
            if pair not in pairs:
                pairs.append(pair)
    return found


async def scan(
    database: AsyncDatabase[Any],
    models: Iterable[type[Document]],
    *,
    v2_compatibility: bool = False,
) -> CompatReport:
    """Count the rows under the old and the new name of every service key
    that a class of a collection uses. Nothing is written. A collection
    whose classes use no key is left out."""
    report: dict[str, CollectionReport] = {}
    for name, (classes, pairs) in key_pairs(models, v2_compatibility).items():
        if not pairs:
            continue
        collection = database[name]
        keys = []
        for key, old, new in pairs:
            if old == new:
                keys.append(KeyReport(key.value, old, new, 0, 0, 0))
                continue
            has_old = {old: {"$exists": True}}
            has_new = {new: {"$exists": True}}
            keys.append(
                KeyReport(
                    key.value,
                    old,
                    new,
                    await collection.count_documents(has_old),
                    await collection.count_documents(has_new),
                    await collection.count_documents(
                        {"$and": [has_old, has_new]}
                    ),
                )
            )
        report[name] = CollectionReport(name, tuple(classes), tuple(keys))
    return CompatReport(report)
