"""The text of the migration file that `beanie compat upgrade` writes: the
command writes a file you can read, then `beanie migrations run` runs it."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from beanie.compat._rename import OnConflict
from beanie.compat._scan import key_pairs
from beanie.exceptions import MigrationError

if TYPE_CHECKING:
    from beanie.documents import Document


def _moves_a_key(model: type[Document], v2_compatibility: bool) -> bool:
    pairs = key_pairs([model], v2_compatibility)
    return any(
        old != new for _, keys in pairs.values() for _, old, new in keys
    )


def migration_text(
    models: Iterable[type[Document]],
    *,
    v2_compatibility: bool = False,
    reverse: bool = False,
    on_conflict: OnConflict | None = None,
    made_on: str,
) -> str:
    """The source of a migration file that moves the 2.x service keys: a
    `Forward` that calls `beanie.compat.rename` and a `Backward` that moves
    the keys the other way. Only the classes that use a moved key are named
    in it. `made_on` is written in the header."""
    used = [m for m in models if _moves_a_key(m, v2_compatibility)]
    if not used:
        raise MigrationError(
            "no class uses a service key that moves",
            hint="There is nothing to put into a migration file.",
        )
    imports: dict[str, list[str]] = {}
    for model in used:
        if "<locals>" in model.__qualname__ or "." in model.__qualname__:
            raise MigrationError(
                f"{model.__qualname__} is not a top level class of its "
                "module, so a migration file cannot import it",
                hint="Move the class to the top level of a module.",
            )
        names = imports.setdefault(model.__module__, [])
        if model.__name__ not in names:
            names.append(model.__name__)
    lines = [
        f"from {module} import {', '.join(names)}"
        for module, names in imports.items()
    ]
    classes = ", ".join(m.__name__ for m in used)
    conflict = f'"{on_conflict}"' if on_conflict else "None"

    def body(name: str, backward: bool) -> list[str]:
        return [
            f"class {name}:",
            f"    @free_fall_migration(document_models=[{classes}])",
            f"    async def {'undo' if backward else 'go'}(self, session):",
            "        await rename(",
            f"            {used[0].__name__}.get_pymongo_database(),",
            f"            [{classes}],",
            f"            v2_compatibility={v2_compatibility},",
            f"            reverse={reverse != backward},",
            "            dry_run=False,",
            f"            on_conflict={conflict},",
            "            session=session,",
            "        )",
        ]

    head = [
        f"# Made by `beanie compat upgrade` on {made_on}.",
        "# Forward moves the service keys of the rows to the names of 3.0,",
        "# Backward moves them back. Run it with `beanie migrations run`.",
        "from beanie.compat import rename",
        "from beanie.migrations import free_fall_migration",
        *lines,
    ]
    parts = ["\n".join(head), "\n".join(body("Forward", False))]
    parts.append("\n".join(body("Backward", True)))
    return "\n\n\n".join(parts) + "\n"
