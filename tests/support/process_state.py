"""BEANI-1748 / BEANI-2080: the reset of the database state of the process
for tests. The narrow reset of the database registries; the public one that
clears everything is `beanie.testing.reset()` (BEANI-277)."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from beanie._odm.database_context import clear_database_state


def reset_state() -> None:
    """Back to a single database process: no database list is kept, no block
    is active, and no collection of another database is cached."""
    clear_database_state()


@contextmanager
def temporary_module(prefix: str) -> Iterator[ModuleType]:
    """A new empty module with a name of its own, registered in
    `sys.modules` for the block (code that is run in it can find its own
    classes by module name) and removed at the end."""
    module = ModuleType(f"{prefix}_{uuid4().hex}")
    sys.modules[module.__name__] = module
    try:
        yield module
    finally:
        sys.modules.pop(module.__name__, None)


@contextmanager
def forgotten_modules(prefix: str) -> Iterator[None]:
    """For the block nothing is changed; at its end every imported module
    whose name starts with `prefix` is forgotten, so that the next test
    imports the package again from its own folder."""
    try:
        yield
    finally:
        for name in [n for n in sys.modules if n.startswith(prefix)]:
            del sys.modules[name]


def _restore(name: str, before: ModuleType | None) -> None:
    if before is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = before


def _execute(name: str, path: Path) -> ModuleType:
    """Run the script as module `name`; a script that fails leaves
    `sys.modules` as it was."""
    spec = spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{path} is not a python file")
    before = sys.modules.get(name)
    module = module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        _restore(name, before)
        raise
    return module


@contextmanager
def loaded_script(name: str, path: Path) -> Iterator[ModuleType]:
    """Import a script that is not in a package (scripts/*.py) under `name`,
    registered in `sys.modules` for the block (its own dataclasses and
    pickles find it by name). At the end, and when the script fails to load,
    the entry that was there before comes back (or goes away)."""
    before = sys.modules.get(name)
    module = _execute(name, path)
    try:
        yield module
    finally:
        _restore(name, before)


def load_script(name: str, path: Path) -> ModuleType:
    """Import the script and leave it registered (for a module that must
    stay known for the whole run; a test prefers `loaded_script`). A script
    that fails to load leaves `sys.modules` as it was."""
    return _execute(name, path)
