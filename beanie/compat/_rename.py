"""The write side of `beanie.compat`: move the service keys of the rows."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase

from beanie.compat._scan import key_pairs
from beanie.exceptions import MigrationError

if TYPE_CHECKING:
    from beanie.documents import Document

OnConflict = Literal["keep-new", "keep-old"]


@dataclass(frozen=True, slots=True, kw_only=True)
class RenameResult:
    """What `rename` did, or with `dry_run` would do: the rows moved by
    collection and key name (`{"notes": {"deleted_at": 12}}`, the name is the
    key that the rows had before), and the rows that had both names and lost
    one (`removed`, same shape)."""

    dry_run: bool
    reverse: bool
    renamed: dict[str, dict[str, int]] = field(default_factory=dict)
    removed: dict[str, dict[str, int]] = field(default_factory=dict)


def _both(first: str, second: str) -> dict[str, Any]:
    return {"$and": [{first: {"$exists": True}}, {second: {"$exists": True}}]}


async def rename(
    database: AsyncDatabase[Any],
    models: Iterable[type[Document]],
    *,
    v2_compatibility: bool = False,
    reverse: bool = False,
    dry_run: bool = True,
    on_conflict: OnConflict | None = None,
    session: AsyncClientSession | None = None,
) -> RenameResult:
    """Move the 2.x service keys to the names of the classes (`reverse`:
    from the names of the classes back to the 2.x names).

    A row that has both names is a conflict: nothing is written and
    `MigrationError` names the collections, unless `on_conflict` says which
    value stays (`"keep-new"` drops the old key of such a row, `"keep-old"`
    drops the new one). The call is idempotent: only rows that still have the
    key to move are touched. With `dry_run` (the default) nothing is
    written and the result tells how many rows would move."""
    pairs = key_pairs(models, v2_compatibility)
    # (collection, key before, key after, old name, new name)
    plan = [
        (name, *((new, old) if reverse else (old, new)), old, new)
        for name, (_, keys) in pairs.items()
        for _, old, new in keys
        if old != new
    ]
    conflicts = []
    for name, source, target, _, _ in plan:
        count = await database[name].count_documents(
            _both(source, target), session=session
        )
        if count:
            conflicts.append((name, source, target, count))
    if conflicts and on_conflict is None:
        listed = ", ".join(
            f"{name}: {count} rows with {source} and {target}"
            for name, source, target, count in conflicts
        )
        raise MigrationError(
            f"rows hold both names of a key ({listed})",
            hint="Decide which value stays: pass on_conflict='keep-new' "
            "(--on-conflict keep-new) or 'keep-old', or fix the rows by "
            "hand.",
        )
    result = RenameResult(dry_run=dry_run, reverse=reverse)
    for name, source, target, old, new in plan:
        collection = database[name]
        both = next(
            (
                c
                for n, s, t, c in conflicts
                if (n, s, t) == (name, source, target)
            ),
            0,
        )
        # the name that a conflict row loses: the old one for keep-new
        drop = old if on_conflict == "keep-new" else new
        if both:
            result.removed.setdefault(name, {})[drop] = both
            if not dry_run:
                await collection.update_many(
                    _both(source, target),
                    {"$unset": {drop: ""}},
                    session=session,
                )
        to_move = {source: {"$exists": True}, target: {"$exists": False}}
        if dry_run:
            count = await collection.count_documents(to_move, session=session)
            # a conflict row that keeps its source key moves too
            count += both if both and drop == target else 0
        else:
            count = (
                await collection.update_many(
                    to_move, {"$rename": {source: target}}, session=session
                )
            ).modified_count
        if count:
            result.renamed.setdefault(name, {})[source] = count
    return result
