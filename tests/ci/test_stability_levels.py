"""BEANI-1883 (decision 73 A of Roman): every public module has a stability
level, written as data next to the public surface: `stable` keeps the semver
promise, `experimental` may change in a minor release with a line in the
changelog, `internal` makes no promise.

1. Every public module of public_surface.json (the old paths of 2.x, the shim
   trees, are outside) has a level in public_stability.json, and the file has
   no module that is gone.
2. The signature of a name of a stable module holds only public types, and
   those are exported from a stable module (or are not Beanie types). The
   types that are not yet are in stable_signature_exceptions.json with the
   reason; the file only shrinks.
3. The page "Versions and compatibility" explains the three levels."""

import ast
import importlib
import inspect
import json
import sys
import typing
from pathlib import Path

from tests.support.process import REPOSITORY

HERE = Path(__file__).parent
ROOT = REPOSITORY
SURFACE = json.loads((HERE / "public_surface.json").read_text("utf-8"))
LEVELS = json.loads((HERE / "public_stability.json").read_text("utf-8"))
EXCEPTIONS = json.loads(
    (HERE / "stable_signature_exceptions.json").read_text("utf-8")
)
OLD_TREES = ("beanie.odm", "beanie.migrations.controllers")
NAMES = ("stable", "experimental", "internal")


def _old_path(module: str) -> bool:
    return any(
        module == tree or module.startswith(tree + ".") for tree in OLD_TREES
    )


def _own_modules() -> list[str]:
    return sorted(name for name in SURFACE if not _old_path(name))


def test_every_public_module_has_a_level():
    missing = [name for name in _own_modules() if name not in LEVELS]
    assert missing == []


def test_the_levels_name_no_module_that_is_gone():
    gone = sorted(set(LEVELS) - set(_own_modules()))
    assert gone == []


def test_a_level_is_one_of_the_three_words():
    wrong = {m: v for m, v in LEVELS.items() if v not in NAMES}
    assert wrong == {}


def test_the_start_list_of_roman_is_in_the_data():
    """Experimental: admin, mcp, introspection, query, queue; stable: the core
    ODM, auth, Frame (decision 73 A)."""
    for module in (
        "beanie.platform.admin",
        "beanie.platform.mcp",
        "beanie.platform.introspection",
        "beanie.platform.explore",
        "beanie.queue",
    ):
        assert LEVELS[module] == "experimental", module
    for module in (
        "beanie",
        "beanie.documents",
        "beanie.fields",
        "beanie.queries",
        "beanie.operators",
        "beanie.actions",
        "beanie.auth",
    ):
        assert LEVELS[module] == "stable", module


def _public_homes() -> dict[int, str]:
    homes: dict[int, str] = {}
    for module, names in SURFACE.items():
        if not names or _old_path(module):
            continue
        try:
            imported = importlib.import_module(module)
        except Exception:
            continue
        for name in names:
            value = getattr(imported, name, None)
            if value is not None:
                homes.setdefault(id(value), module)
    return homes


def _beanie_classes(annotation: typing.Any) -> typing.Iterator[type]:
    if isinstance(annotation, type):
        # `Page[int]` is a class made from `Page`: judge `Page`
        meta = getattr(annotation, "__pydantic_generic_metadata__", None)
        if meta and meta.get("origin") is not None:
            annotation = meta["origin"]
        if annotation.__module__.startswith("beanie"):
            yield annotation
    origin = typing.get_origin(annotation)
    if isinstance(origin, type) and origin.__module__.startswith("beanie"):
        yield from _beanie_classes(
            origin
        )  # `AuthSessions[Any]` is judged by `AuthSessions`
    for argument in typing.get_args(annotation):
        if isinstance(argument, (list, tuple)):
            for item in argument:
                yield from _beanie_classes(item)
        else:
            yield from _beanie_classes(argument)


def _callables(
    module: str, homes: dict[int, str]
) -> typing.Iterator[tuple[str, typing.Any]]:
    """The functions of the public names of a module; of a class, the methods
    that it or a private base defines (a method of another public class is
    judged there)."""
    imported = importlib.import_module(module)
    for name in SURFACE[module] or ():
        value = getattr(imported, name, None)
        if value is None or homes.get(id(value)) != module:
            continue  # a name that another public module defines is judged there
        if isinstance(value, type):
            for member in dir(value):
                if member.startswith("_") and member != "__init__":
                    continue
                definer = next(
                    (base for base in value.__mro__ if member in vars(base)),
                    value,
                )
                if definer is not value and id(definer) in homes:
                    continue
                if not definer.__module__.startswith("beanie"):
                    continue  # a method of pydantic or of the standard library
                raw = vars(definer)[member]
                function = getattr(raw, "__func__", raw)
                if isinstance(raw, property):
                    function = raw.fget  # a property is read by its getter
                if inspect.isfunction(function) and (
                    function.__module__.startswith("beanie")
                ):  # not a function that pydantic generated
                    yield f"{module}.{name}.{member}", function
        elif inspect.isfunction(value):
            yield f"{module}.{name}", value


def _names_for_annotations(function: typing.Any) -> dict[str, typing.Any]:
    """The names that a module imports only under `if TYPE_CHECKING:`, so the
    annotations that use them can be read."""
    # The file of the function, not `inspect.getmodule`: a public name can
    # have its `__module__` rewritten to the package (BEANI-1889).
    source_file = function.__code__.co_filename
    names: dict[str, typing.Any] = {}
    if not Path(source_file).is_file():  # a generated one, such as a dataclass
        source_file = getattr(
            sys.modules.get(function.__module__), "__file__", None
        )
    if not source_file or not Path(source_file).is_file():
        return names
    tree = ast.parse(Path(source_file).read_text("utf-8"))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.If)
            and "TYPE_CHECKING" in ast.unparse(node.test)
        ):
            continue
        for item in ast.walk(node):
            if isinstance(item, ast.ImportFrom) and item.level == 0:
                for alias in item.names:
                    try:
                        source = importlib.import_module(item.module or "")
                        names[alias.asname or alias.name] = getattr(
                            source, alias.name
                        )
                    except (ImportError, AttributeError):
                        continue
    return names


def _problems() -> tuple[dict[str, set[str]], set[str]]:
    """(type -> where it is used, callables whose annotations cannot be read)
    for the stable modules."""
    homes = _public_homes()
    bad: dict[str, set[str]] = {}
    unread: set[str] = set()
    for module in _own_modules():
        if LEVELS.get(module) != "stable" or not SURFACE[module]:
            continue
        try:
            for owner, function in _callables(module, homes):
                try:
                    hints = typing.get_type_hints(
                        function, localns=_names_for_annotations(function)
                    )
                except Exception:
                    unread.add(owner)
                    continue
                for hint in hints.values():
                    for cls in _beanie_classes(hint):
                        home = homes.get(id(cls))
                        if home is None or LEVELS.get(home) != "stable":
                            key = f"{cls.__module__}.{cls.__qualname__}"
                            bad.setdefault(key, set()).add(owner)
        except ImportError:
            continue
    return bad, unread


def test_a_stable_signature_holds_only_stable_public_types():
    bad, _ = _problems()
    new = sorted(set(bad) - set(EXCEPTIONS["types"]))
    assert new == [], (
        "These Beanie types stand in the signature of a stable name but are "
        "private or exported from a module that is not stable. Give each a "
        f"public home, or take it out of the signature: {new}"
    )


def test_the_exception_list_of_types_has_no_type_that_is_fixed():
    bad, _ = _problems()
    fixed = sorted(set(EXCEPTIONS["types"]) - set(bad))
    assert fixed == [], (
        f"Remove from stable_signature_exceptions.json: {fixed}"
    )


def test_the_signatures_that_cannot_be_read_only_shrink():
    _, unread = _problems()
    new = sorted(unread - set(EXCEPTIONS["unread"]))
    fixed = sorted(set(EXCEPTIONS["unread"]) - unread)
    assert new == []
    assert fixed == [], f"Remove from the file: {fixed}"


def test_the_page_explains_the_three_levels():
    text = (ROOT / "docs" / "project" / "versions.md").read_text("utf-8")
    for word in ("`stable`", "`experimental`", "`internal`"):
        assert word in text


def test_the_test_reads_init_the_getters_of_properties_and_generic_aliases():
    homes = _public_homes()
    read = {owner for owner, _ in _callables("beanie.fields", homes)}
    assert "beanie.fields.FieldRef.__init__" in read
    read = {owner for owner, _ in _callables("beanie.documents", homes)}
    assert "beanie.documents.DocumentState.lifecycle" in read  # a property
    # `AuthSessions[Any]` is judged by its origin `AuthSessions`
    from beanie.auth._core._sessions import AuthSessions

    found = set(_beanie_classes(AuthSessions[typing.Any]))
    assert AuthSessions in found
