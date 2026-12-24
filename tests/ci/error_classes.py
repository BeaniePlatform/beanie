"""The error classes of Beanie that are written in the exceptions modules
and the driver wrappers, found once for the tests of the codes and of the
docs table of codes (tests/ci/test_error_codes.py,
tests/docs_odm/test_errors_codes_table.py)."""

import ast
import importlib
import inspect
import pathlib
import types

from beanie.exceptions._core import BeanieError

MODULES = [
    "beanie.exceptions._core",
    "beanie.exceptions._driver",
    "beanie.exceptions._explore",
    "beanie.exceptions._access",
    "beanie.exceptions._admin",
    "beanie.exceptions._auth",
    "beanie.exceptions._charts",
    "beanie.exceptions._fastapi",
    "beanie.exceptions._introspection",
    "beanie.exceptions._mcp",
    "beanie.exceptions._migrations",
    "beanie.exceptions._error_code",
    "beanie._odm.utils.driver_errors",
]


def _defined_in(module: types.ModuleType) -> set[str]:
    """The names of the classes written in the file of `module`."""
    assert module.__file__ is not None, f"{module.__name__} has no file"
    tree = ast.parse(pathlib.Path(module.__file__).read_text("utf-8"))
    return {n.name for n in tree.body if isinstance(n, ast.ClassDef)}


def classes() -> list[type[BeanieError]]:
    found: list[type[BeanieError]] = []
    for name in MODULES:
        module = importlib.import_module(name)
        defined = _defined_in(module)
        found += [
            cls
            for cls in vars(module).values()
            if inspect.isclass(cls)
            and issubclass(cls, BeanieError)
            and cls is not BeanieError
            # `__module__` of an exported class is the package path (row
            # 846 B), so the source of the file says where it is defined
            and cls.__name__ in defined
            and not cls.__name__.startswith("_")
        ]
    return found
