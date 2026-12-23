"""
The tables `[collections.NAME]` of the shared config: rules for one
collection written as data. One reader for `beanie admin` and `beanie mcp`,
the same keys in both. The tables are read once at start into frozen
records and nothing changes them while the server runs. A key that does not
exist is a start error with a hint, never ignored.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.utils.error_text import log_text
from beanie._rights_patterns import (
    Matcher,
    Name,
    Prefix,
    matches_any,
    unmatched_matchers,
)
from beanie.database import Database
from beanie.exceptions._access import AccessError
from beanie.platform.access._accounts import service_deny_matchers
from beanie.platform.access._journal import HistoryTtl, parse_toml_ttl

NO_SOFT_DELETE = (
    "soft delete is a setting of the model: set Settings.use_soft_delete = "
    "True on it."
)
# the keys a table has, and what each is for
KEYS = ("history_ttl", "run_hooks")


class CollectionRules(BaseModel):
    """What the config says about one collection (a frozen pydantic model that
    refuses unknown keys: the user passes it in)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    history_ttl: HistoryTtl | None = None
    # off (the default): the collection is written by query, and an insert
    # runs no hook; on: it may also be written by object and its hooks run
    run_hooks: bool = False

    def ttl(self) -> HistoryTtl | None:
        """The journal span of this collection: a timedelta, Keep.FOREVER or None."""
        return self.history_ttl


def _check_collection_name(where: str, name: str) -> None:
    if not name or "$" in name or "\x00" in name:
        raise AccessError(
            f"{where}: {name!r} is not a collection name.",
            hint="A collection name is not empty and has no $ and no null "
            "character, for example orders.",
        )


def hooks_on(collections: Mapping[str, CollectionRules]) -> frozenset[str]:
    """The collections whose `run_hooks` is on, in the form the data service
    takes."""
    return frozenset(
        name for name, rules in collections.items() if rules.run_hooks
    )


def merge_rules(
    configured: Mapping[str, CollectionRules],
    code: Mapping[str, CollectionRules],
) -> Mapping[str, CollectionRules]:
    """
    The rules of the config filled by the rules the code gives for the same
    collections (what `ModelAdmin` sets). One entry per collection holds both;
    a key set in both places is a start error, never a silent choice.
    """
    merged = dict(configured)
    for name, given in code.items():
        base = merged.get(name, CollectionRules())
        twice = sorted(base.model_fields_set & given.model_fields_set)
        if twice:
            raise AccessError(
                f"{name}: {', '.join(twice)} is set in the code and in the "
                "config; keep one.",
                hint=f"Set {twice[0]} in the code or in the config "
                f"([collections.{name}]), not in both.",
            )
        merged[name] = base.model_copy(
            update={key: getattr(given, key) for key in given.model_fields_set}
        )
    return MappingProxyType(merged)


async def warn_unmodeled(
    database: AsyncDatabase[Any],
    models: Iterable[str],
    service_collection: str,
    said: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """Say in the log which collections of the database have no model
    (`models` are the collection names of the models given): they are not
    shown, not read and not joined from. The service collections and the
    system ones are never named. It only warns, the start goes on. The
    answer is the set that was found; a caller that connects again gives it
    back as `said`, so the same set is not said twice."""
    names = await Database(database).collections()
    modeled = set(models)
    hidden = service_deny_matchers(service_collection)
    skipped = sorted(
        name
        for name in names
        if name not in modeled and not matches_any(hidden, name)
    )
    found = frozenset(skipped)
    if skipped and found != said:
        logging.getLogger("beanie.platform.access").warning(
            "collections without a model are not shown in %s: %s "
            "(add their models to --models to see them)",
            database.name,
            ", ".join(log_text(name) for name in skipped),
        )
    return found


async def warn_unmatched(
    collections: Mapping[str, CollectionRules],
    database: AsyncDatabase[Any],
    models: Iterable[str] = (),
    *,
    select_names: Iterable[str] = (),
    select_prefixes: Iterable[str] = (),
    exclude_names: Iterable[str] = (),
    exclude_prefixes: Iterable[str] = (),
) -> None:
    """Say in the log, once at start, which `[collections.NAME]` table or
    policy matcher names neither a collection of the database nor the
    collection of a model (`models`): most often a typo. It only warns, the
    start goes on."""
    groups: tuple[tuple[str, tuple[Matcher, ...]], ...] = (
        ("select_names", tuple(Name(n) for n in select_names)),
        ("select_prefixes", tuple(Prefix(p) for p in select_prefixes)),
        ("exclude_names", tuple(Name(n) for n in exclude_names)),
        ("exclude_prefixes", tuple(Prefix(p) for p in exclude_prefixes)),
    )
    if not collections and not any(matchers for _, matchers in groups):
        return
    known = set(models) | set(await Database(database).collections())
    log = logging.getLogger("beanie.platform.access")
    for name in collections:
        if name not in known:
            log.warning(
                "table [collections.%s] matches no collection in %s",
                name,
                database.name,
            )
    for label, matchers in groups:
        for matcher in unmatched_matchers(matchers, known):
            log.warning(
                "%s %s matches no collection in %s",
                label,
                matcher,
                database.name,
            )


def read_collection_tables(
    tables: object, where: str = "the config"
) -> Mapping[str, CollectionRules]:
    """
    The rules by collection name, from the value of the `collections` key.
    A key that is not a setting, a value of the wrong kind or a `soft_delete`
    key stops the start with the fix.
    """
    if not isinstance(tables, Mapping):
        raise AccessError(
            f"{where}: collections must be tables, one per collection.",
            hint="Write [collections.orders] and the settings under it.",
        )
    found: dict[str, CollectionRules] = {}
    for name, table in tables.items():
        _check_collection_name(where, name)
        label = f"{where}: [collections.{name}]"
        if not isinstance(table, Mapping):
            raise AccessError(
                f"{label} must be a table.",
                hint="Write [collections.orders] and the settings under it.",
            )
        values: dict[str, Any] = {}
        for key, value in table.items():
            if key == "soft_delete":
                raise AccessError(
                    f"{label} soft_delete: {NO_SOFT_DELETE}",
                    hint="Set it on the model, or drop soft_delete here.",
                )
            if key not in KEYS:
                raise AccessError(
                    f"{label} {key} is not a setting.",
                    hint="The settings are " + ", ".join(KEYS) + ".",
                )
            values[key] = value
        if "history_ttl" in values:
            values["history_ttl"] = parse_toml_ttl(
                values["history_ttl"], label=f"{label} history_ttl"
            )
        if "run_hooks" in values and not isinstance(values["run_hooks"], bool):
            raise AccessError(
                f"{label} run_hooks must be true or false.",
                hint="Write run_hooks = true to run the hooks of the model "
                "when this collection is written by object.",
            )
        found[name] = CollectionRules(**values)
    return MappingProxyType(found)
