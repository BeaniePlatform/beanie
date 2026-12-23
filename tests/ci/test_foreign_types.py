"""BEANI-1907 (decision 91 B of Roman): a public signature holds no type of a
foreign library. Allowed: Beanie itself, the standard library, pymongo (and
its bson and gridfs), pydantic (with its helpers), and the modules that adapt
Beanie to a framework (`ADAPTERS`), whose purpose is the type of that
framework. Everything else is an own type or a Protocol that the foreign type
satisfies.

`EXCEPTIONS` is the list of the places that are not yet fixed or are allowed
on purpose; it only gets shorter: a place on the list that is clean fails the
test until it is removed from the list.
"""

import ast
import importlib
import inspect
import json
import sys
import types
import typing
import warnings
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
SURFACE = json.loads((HERE / "public_surface.json").read_text("utf-8"))

ALLOWED_ROOTS = (
    set(sys.stdlib_module_names)
    | {"beanie", "pymongo", "bson", "gridfs", "pydantic", "pydantic_core"}
    | {"typing_extensions", "annotated_types", "builtins"}
)
ADAPTERS = (
    "beanie.fastapi",
    "beanie.auth.fastapi",
    "beanie.auth.starlette",
    "beanie.graphql",
    "beanie.platform.admin.embedded",  # mounts the admin into a Starlette app
    "beanie.mypy_plugin",
)
DUNDERS = ("__call__", "__aenter__", "__aexit__", "__getitem__")
# where: foreign type (the place is `module.Name.member`)
EXCEPTIONS: dict[str, str] = {
    "beanie.exceptions.CSRFRejectedError.__bases__": "Starlette "
    "AuthenticationMiddleware only catches "
    "starlette.authentication.AuthenticationError (BEANI-2274)",
    "beanie.platform.admin.create_admin_app": "builds a FastAPI app: the type of the "
    "framework is its purpose",
    "beanie.platform.admin.admin_lifespan": "takes the FastAPI app that "
    "create_admin_app built: the type of the framework is its purpose",
}


def _type_checking_names(module: str) -> dict[str, Any]:
    """The names a module imports under `if TYPE_CHECKING:`, for the
    annotations that are text."""
    namespace: dict[str, Any] = {}
    try:
        source = Path(sys.modules[module].__file__ or "").read_text("utf-8")
    except (KeyError, OSError):
        return namespace
    for node in ast.parse(source).body:
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(
            node.test
        ):
            for statement in node.body:
                try:
                    exec(ast.unparse(statement), namespace)
                except Exception:
                    continue
    return namespace


def _roots(annotation: Any, seen: set[int]) -> set[str]:
    found: set[str] = set()
    if annotation is None or id(annotation) in seen:
        return found
    seen.add(id(annotation))
    if isinstance(annotation, str | int | float | bool | bytes):
        return found
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is not None or args:
        if origin is not None:
            found |= _roots(origin, seen)
        for arg in args:
            for part in arg if isinstance(arg, list | tuple) else [arg]:
                found |= _roots(part, seen)
        return found
    if isinstance(annotation, typing.TypeVar):
        for bound in (annotation.__bound__, *annotation.__constraints__):
            found |= _roots(bound, seen)
        return found
    module = getattr(annotation, "__module__", None)
    qualname = getattr(annotation, "__qualname__", None)
    if module and qualname:
        found.add(f"{module}.{qualname}")
    return found


def _import_roots(module: str) -> dict[str, str]:
    """name -> root package, for every import in the file of a module, also
    inside `if TYPE_CHECKING:` and inside functions."""
    try:
        source = Path(sys.modules[module].__file__ or "").read_text("utf-8")
    except (KeyError, OSError):
        return {}
    roots: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots[(alias.asname or alias.name).split(".")[0]] = (
                    alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom):
            root = (
                "beanie" if node.level else (node.module or "").split(".")[0]
            )
            for alias in node.names:
                roots[alias.asname or alias.name] = root
    return roots


def _foreign_by_text(function: Any) -> list[str]:
    """When the hints do not resolve (a name that only a type checker
    knows): the names in the annotation texts, by the import they came from."""
    roots = _import_roots(function.__module__)
    found: list[str] = []
    for name, annotation in getattr(function, "__annotations__", {}).items():
        text = annotation if isinstance(annotation, str) else None
        if text is None:
            continue
        try:
            names = {
                node.id
                for node in ast.walk(ast.parse(text, mode="eval"))
                if isinstance(node, ast.Name)
            }
        except SyntaxError:
            continue
        for used in sorted(names):
            root = roots.get(used)
            if root and root not in ALLOWED_ROOTS:
                found.append(f"{name}: {root}.{used}")
    return found


def _foreign(function: Any) -> list[str]:
    try:
        hints = typing.get_type_hints(
            function, localns=_type_checking_names(function.__module__)
        )
    except Exception:
        return _foreign_by_text(function)
    found: list[str] = []
    for name, annotation in hints.items():
        for root in sorted(_roots(annotation, set())):
            if root.split(".")[0] not in ALLOWED_ROOTS:
                found.append(f"{name}: {root}")
    return found


CHECKED: set[str] = set()


def _places() -> dict[str, list[str]]:
    """Every public function, class and public member of a class defined in
    Beanie, with the foreign types of its signature."""
    result: dict[str, list[str]] = {}

    def add(place: str, function: Any) -> None:
        if not inspect.isfunction(function):
            return
        found = _foreign(function)
        if found:
            result[place] = found

    for module, names in sorted(SURFACE.items()):
        if not names or module.startswith(ADAPTERS):
            continue
        try:
            # a shim of a Beanie 2 path warns when it is imported for the
            # first time; the warning is the shim's own, not this test's
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                imported = importlib.import_module(module)
        except ModuleNotFoundError as error:
            # the extra of an optional library is not installed here (CI
            # installs them all); any other failure to import is a failure
            if (error.name or "beanie").split(".")[0] == "beanie":
                raise
            continue
        CHECKED.add(module)
        for name in sorted(names):
            value = getattr(imported, name, None)
            where = f"{module}.{name}"
            if isinstance(value, type) and value.__module__.startswith(
                "beanie"
            ):
                add(f"{where}.__init__", typing.cast("Any", value).__init__)
                own = {
                    name: note
                    for name, note in vars(value)
                    .get("__annotations__", {})
                    .items()
                    if not name.startswith("_")
                }
                if own:
                    stub = types.FunctionType(
                        (lambda: None).__code__, {"__name__": value.__module__}
                    )
                    stub.__module__ = value.__module__
                    stub.__annotations__ = own
                    found = _foreign(stub)
                    if found:
                        result[f"{where}.attributes"] = found
                for base in value.__bases__:
                    root = base.__module__.split(".")[0]
                    if root not in ALLOWED_ROOTS:
                        result[f"{where}.__bases__"] = [
                            f"{base.__module__}.{base.__qualname__}"
                        ]
                for member, raw in vars(value).items():
                    if member.startswith("_") and member not in DUNDERS:
                        continue
                    if isinstance(raw, classmethod | staticmethod):
                        raw = raw.__func__
                    elif isinstance(raw, property):
                        raw = raw.fget
                    if inspect.isfunction(raw):
                        add(f"{where}.{member}", raw)
            elif inspect.isfunction(value):
                add(where, value)
    return result


def test_no_public_signature_holds_a_foreign_type():
    found = {
        place: types
        for place, types in _places().items()
        if place not in EXCEPTIONS
    }
    assert not found, (
        "A public signature names a type of a foreign library. Use an own "
        "type or a Protocol that the foreign type satisfies:\n  "
        + "\n  ".join(f"{place}: {types}" for place, types in found.items())
    )


def test_the_exceptions_only_get_shorter():
    places = _places()
    clean = [
        place
        for place in EXCEPTIONS
        if place not in places
        and any(place.startswith(f"{m}.") for m in CHECKED)
    ]
    assert not clean, f"remove from EXCEPTIONS, they are clean now: {clean}"
