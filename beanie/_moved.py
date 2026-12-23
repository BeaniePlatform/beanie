"""Old import paths that still work for a while.

A package that gave a name to another module keeps a module `__getattr__`
(PEP 562) built here. An old import of a moved name still works and warns
with the new import. The moved names are not in `dir()` and not in `__all__`.
An old path is removed no earlier than three releases and three months after
the first release that warns. The guide `docs/project/migrating-from-2x.md`
lists the new import of each name.
"""

import importlib
import sys
from collections.abc import Callable
from typing import Any

from beanie._deprecation import warn_deprecated
from beanie._renames import by_old
from beanie.exceptions import RemovedNameError


def _asked_by_the_import_system() -> bool:
    """`from package import name` first asks `hasattr(package, name)` from
    inside the import system, then reads the name from the line of the user:
    only the second read warns, so one import gives one warning."""
    caller = sys._getframe(2).f_code
    return (
        caller.co_filename == "<frozen importlib._bootstrap>"
        and caller.co_name == "_handle_fromlist"
    )


def old_names(package: str, *, extra_frames: int = 0) -> Callable[[str], Any]:
    """
    A module `__getattr__` for `package`. It looks the name up in the table
    of renames (`beanie/_renames.json`): a moved name is imported from its new
    place and the caller gets a DeprecationWarning that names the new import.
    """

    def __getattr__(name: str) -> Any:
        rename = by_old().get((package, name))
        if rename is not None and rename.kind == "removed":
            raise RemovedNameError(
                f"`{package}.{name}` was removed in Beanie "
                f"{rename.since}: {rename.hint}",
                hint="Use the name the text gives instead, or the migration guide for the removed one.",
            )
        if rename is None or rename.new_module is None:
            raise AttributeError(
                f"module {package!r} has no attribute {name!r}"
            )
        in_place = rename.new_module == package
        if not _asked_by_the_import_system():
            warn_deprecated(
                name if in_place else f"{package}.{name}",
                (rename.new_name or name) if in_place else rename.new or "",
                stacklevel=2 + extra_frames,
            )
        return getattr(
            importlib.import_module(rename.new_module), rename.new_name or name
        )

    return __getattr__


def publish(module: str, names: list[str]) -> None:
    """
    Make the classes and functions of a facade module say that they live
    there: `Link.__module__` is `beanie.fields`, not `beanie._odm.fields.link`.
    Reprs, error texts and pickles then show the public path. Values that
    have no `__module__` of their own (enum members, `Annotated` aliases)
    are left alone.
    """
    import sys
    import types

    namespace = vars(sys.modules[module])
    for name in names:
        value = namespace[name]
        if isinstance(value, (type, types.FunctionType)) and getattr(
            value, "__module__", ""
        ).startswith(
            (
                "beanie._odm",
                "beanie.migrations",
                "beanie._encryption",
                "beanie.platform.access._",
            )
        ):
            value.__module__ = module
