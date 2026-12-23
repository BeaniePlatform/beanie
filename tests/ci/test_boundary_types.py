"""BEANI-1847 (C19b, row 844 A of Roman): the INPUT rule. A class the user
passes in or builds (an argument or setting of a public function, a marker in
`Annotated`, a settings object) is a pydantic model. A class the user only
receives, and the internal objects, stay `@dataclass(frozen=True, slots=True)`.

Two tests:

- the markers and the settings of the Core part are pydantic models;
- a class that a public function takes as an argument is not a dataclass,
  except the rows of `dataclass_input_exceptions.json`. The list can only
  shrink: a row whose class is no longer a dataclass, or no longer taken by
  a public function, fails, so it has to be removed. The rows of the Auth,
  Access and Admin packages belong to their own clusters of 1847.
"""

import dataclasses
import importlib
import inspect
import json
import typing
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from beanie.exceptions import UsageError

HERE = Path(__file__).parent
SURFACE = json.loads((HERE / "public_surface.json").read_text())
EXCEPTIONS: dict[str, str] = json.loads(
    (HERE / "dataclass_input_exceptions.json").read_text()
)

CORE_MODELS = [
    "beanie._odm.fields.stored_file.FileRule",
    "beanie._odm.fields.vector.Vector",
    "beanie._odm.fields.vector.Embedded",
    "beanie._odm.fields.vector.VectorFilter",
    "beanie.documents.DocumentConfig",
    "beanie.documents.ViewConfig",
    "beanie.platform.mcp.McpConfig",
]


def _load(path: str) -> type:
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


@pytest.mark.parametrize("path", CORE_MODELS)
def test_a_marker_or_setting_of_the_core_is_a_pydantic_model(path):
    cls = _load(path)
    assert issubclass(cls, BaseModel)
    assert not dataclasses.is_dataclass(cls)
    assert cls.model_config.get("frozen") is True
    assert cls.model_config.get("extra") == "forbid"


def _classes(annotation: object, seen: set[int]) -> Iterator[type]:
    if id(annotation) in seen:
        return
    seen.add(id(annotation))
    if isinstance(annotation, type):
        yield annotation
    for argument in typing.get_args(annotation):
        for part in argument if isinstance(argument, list) else [argument]:
            yield from _classes(part, seen)


def _functions(obj: object) -> Iterator[tuple[str, typing.Any]]:
    if inspect.isfunction(obj):
        yield obj.__name__, obj
    if not inspect.isclass(obj):
        return
    if issubclass(obj, BaseModel):
        # the fields of a model are what the user passes in
        yield obj.__name__, obj
    for name, member in vars(obj).items():
        if name.startswith("_") and name != "__init__":
            continue
        function = (
            member.__func__
            if isinstance(member, classmethod | staticmethod)
            else member
        )
        if inspect.isfunction(function):
            yield f"{obj.__name__}.{name}", function


def _annotations(thing: typing.Any) -> dict[str, object]:
    if inspect.isclass(thing):
        return {
            name: field.annotation
            for name, field in typing.cast(
                "type[BaseModel]", thing
            ).model_fields.items()
        }
    try:
        return typing.get_type_hints(thing, include_extras=True)
    except (NameError, UsageError):
        # a name that only a type checker imports (or a type that cannot be
        # resolved here): the text is searched for the names of the
        # dataclasses below
        return dict(inspect.get_annotations(thing))


def _taken_dataclasses() -> dict[str, str]:
    """Every dataclass of beanie that a public function takes as (part of)
    an argument, with one place where it is taken."""
    found: dict[str, str] = {}
    names: dict[str, type] = {}
    modules = []
    for module_name, names_in in SURFACE.items():
        if not isinstance(names_in, list):
            continue
        try:
            # a shim of a Beanie 2 path warns when it is imported for the
            # first time; the warning is the shim's own, not this test's
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                module = importlib.import_module(module_name)
        except ImportError:  # an extra that is not installed here
            continue
        modules.append((module_name, module, names_in))
        for name in names_in:
            obj = getattr(module, name, None)
            if dataclasses.is_dataclass(obj) and isinstance(obj, type):
                names[obj.__name__] = obj
    for module_name, module, names_in in modules:
        for name in names_in:
            for label, function in _functions(getattr(module, name, None)):
                for argument, annotation in _annotations(function).items():
                    if argument == "return":
                        continue
                    where = f"{module_name}:{label}({argument})"
                    if isinstance(annotation, str):
                        for short, cls in names.items():
                            if short in annotation:
                                found.setdefault(_path(cls), where)
                        continue
                    for cls in _classes(annotation, set()):
                        if dataclasses.is_dataclass(cls) and (
                            cls.__module__.startswith("beanie")
                        ):
                            found.setdefault(_path(cls), where)
    return found


def _path(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _importable(path: str) -> bool:
    """A row of a package whose extra is not installed here is not judged."""
    try:
        _load(path)
    except ImportError:
        return False
    return True


def test_a_class_a_public_function_takes_is_not_a_dataclass():
    taken = _taken_dataclasses()
    new = {k: v for k, v in taken.items() if k not in EXCEPTIONS}
    assert not new, (
        "a dataclass is taken as an argument or setting of a public "
        "function (row 844 A: the user passes it in, so it is a pydantic "
        f"model): {new}"
    )


def test_the_exception_list_only_shrinks():
    taken = _taken_dataclasses()
    gone = sorted(k for k in EXCEPTIONS if k not in taken and _importable(k))
    assert not gone, (
        f"remove these rows of dataclass_input_exceptions.json, the class "
        f"is no longer a dataclass taken by a public function: {gone}"
    )
