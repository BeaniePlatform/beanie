"""BEANI-1903 (decisions 85 A and 87 A): the form of a call of the public API.
Data go by position, every setting goes by name after `*`. The scan reads
`inspect.signature` of every public callable of `public_surface.json`: the
functions, the constructors of the classes and their public methods.

A violation that is still there is named in `call_form_exceptions.json` with
the rule it breaks. The list only gets shorter: a name in the list that no
longer breaks its rule fails the test (delete it), and a violation that is
not in the list fails the test. The five dangerous places of decision 85 A
(`Document.replace`, `save_changes`, `delete`, `distinct`, `init_beanie`) are
never allowed in the list."""

import importlib
import inspect
import json
import re
import typing
import warnings
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).parent
SURFACE = json.loads((HERE / "public_surface.json").read_text())
EXCEPTIONS = set(json.loads((HERE / "call_form_exceptions.json").read_text()))
DANGEROUS = {
    "beanie.documents.Document.replace",
    "beanie.documents.Document.save_changes",
    "beanie.documents.Document.delete",
    "beanie._odm.interfaces.aggregate.AggregateModelInterface.distinct",
    "beanie._odm.utils.init.orchestrator.init_beanie",
}
# Rule 85 A names its exceptions: a listed entry has a reason, and a list
# entry without one fails. Row 855 (Roman): the one flag that is the value of
# an operator reads naturally by position, `Exists(field, False)`.
REASONS = {
    "beanie._odm.operators.find.element.Exists.__init__:bool-by-position:value": (
        "the one flag that is the value of an operator (row 855)"
    ),
    "beanie.platform.admin._app.AdminConfig.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form (the signature "
        "pydantic builds), the `__init__` only adds the rules that raise "
        "AdminSettingsError with a code and a hint (BEANI-2304)"
    ),
    "beanie.platform.admin._panel_sessions.SessionSettings.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form (the signature "
        "pydantic builds), `__init__` checks idle <= absolute first so "
        "callers get AdminSettingsError with a hint"
    ),
    "beanie._odm.fields.search.SearchIndex.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form (the signature "
        "pydantic builds), the `__init__` only adds the rule that raises "
        "SearchDefinitionError with a hint instead of a ValidationError "
        "(BEANI-2362, F50)"
    ),
    "beanie.auth._tokens.Session.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form, `__init__` checks "
        "duration rules first so callers get AuthSetupError with a hint "
        "(BEANI-2305)"
    ),
    "beanie.auth.external.Create.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form, `__init__` checks "
        "provider and group_roles rules first so callers get JWTSetupError "
        "with a hint (BEANI-2305)"
    ),
    "beanie.auth.external.Lookup.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form, `__init__` checks "
        "provider rules first so callers get JWTSetupError with a hint "
        "(BEANI-2305)"
    ),
    "beanie.auth.oauth._assurance.Assurance.__init__:var-keyword:data": (
        "a pydantic model: its fields are the call form, `__init__` checks "
        "factors and max_age rules first so callers get OAuthSetupError "
        "with a hint (BEANI-2305)"
    ),
}
SETTINGS = {"session", "bulk_writer"}
ALLOWED_VAR_KEYWORD = {
    "pymongo_kwargs",
    # the options of a find: a TypedDict, `FindOptions` (BEANI-2071)
    "options",
    "fields",
    "named",
    "values",
    "branches",
    "names",
    "searches",
    # the named accumulators of `agg(...)` of a Frame group or bucket: data by name
    "accumulators",
    # keyword conditions given as data (ElemMatch)
    "conditions",
    # the keyword arguments that beanie_lifespan hands to init_beanie
    "init_options",
}
POSITIONAL = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
)


def _callables() -> dict[str, Any]:
    with warnings.catch_warnings():
        # a deprecated module or name still answers; the scan reads quietly
        warnings.simplefilter("ignore", DeprecationWarning)
        return _read_surface()


def _read_surface() -> dict[str, Any]:
    """Every public callable: the qualified name of the place where it is
    defined (not the facade it is exported from) -> the callable."""
    found: dict[str, Any] = {}
    for module_name, names in SURFACE.items():
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for name in names or []:
            member = getattr(module, name, None)
            if inspect.isclass(member):
                _add_class(found, member)
            elif inspect.isfunction(member):
                found[f"{member.__module__}.{member.__qualname__}"] = member
    return found


def _members(cls: type) -> dict[str, Any]:
    """The members of the class and of the classes of Beanie it inherits
    from (a mixin such as `AggregateModelInterface` gives public methods to
    `Document`); the nearest definition wins."""
    members: dict[str, Any] = {}
    for base in reversed(cls.__mro__):
        if base.__module__.split(".")[0] == "beanie":
            members.update(vars(base))
    return members


def _add_class(found: dict[str, Any], cls: type) -> None:
    for name, member in _members(cls).items():
        if name.startswith("_") and name != "__init__":
            continue
        function = (
            member.__func__
            if isinstance(member, (classmethod, staticmethod))
            else member
        )
        if inspect.isfunction(function):
            if function.__module__.split(".")[0] != "beanie":
                continue
            found[f"{function.__module__}.{function.__qualname__}"] = function


def _is_bool(annotation: Any) -> bool:
    """`bool`, or a union with `bool` (`bool | None`), also when the
    annotation is a string (`from __future__ import annotations`)."""
    if annotation is bool:
        return True
    if isinstance(annotation, str):
        return re.search(r"\bbool\b", annotation) is not None
    return bool in typing.get_args(annotation)


def _violations(function: Any, owner_has_one_parameter: bool) -> list[str]:
    try:
        parameters = list(inspect.signature(function).parameters.values())
    except (TypeError, ValueError):
        return []
    found = []
    for position, parameter in enumerate(parameters):
        if parameter.name in {"self", "cls"} and position == 0:
            continue
        positional = parameter.kind in POSITIONAL
        if positional and parameter.name in SETTINGS:
            if not owner_has_one_parameter:
                found.append(f"setting-by-position:{parameter.name}")
        if positional and (
            _is_bool(parameter.annotation)
            or isinstance(parameter.default, bool)
        ):
            if not owner_has_one_parameter:
                found.append(f"bool-by-position:{parameter.name}")
        if (
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            and parameter.name not in ALLOWED_VAR_KEYWORD
        ):
            found.append(f"var-keyword:{parameter.name}")
    return found


def scan() -> set[str]:
    out = set()
    for name, function in _callables().items():
        count = len(
            [
                p
                for p in inspect.signature(function).parameters.values()
                if p.name not in {"self", "cls"}
            ]
        )
        for rule in _violations(function, count == 1):
            out.add(f"{name}:{rule}")
    return out


FOUND = scan()


def test_every_violation_is_in_the_list():
    new = sorted(FOUND - EXCEPTIONS)
    assert new == []


def test_the_list_holds_only_violations_that_are_still_there():
    stale = sorted(EXCEPTIONS - FOUND)
    assert stale == []


def test_every_exception_has_its_reason():
    assert sorted(EXCEPTIONS - set(REASONS)) == []
    assert sorted(set(REASONS) - EXCEPTIONS) == []


@pytest.mark.parametrize("place", sorted(DANGEROUS))
def test_a_dangerous_place_is_never_allowed_in_the_list(place):
    assert [e for e in EXCEPTIONS if e.startswith(place + ":")] == []
    assert [e for e in FOUND if e.startswith(place + ":")] == []


def test_the_scan_sees_a_flag_written_as_a_string_or_a_union():
    def text_flag(first, dry_run: "bool", reverse: "bool | None" = None): ...

    def union_flag(first, dry_run: bool | None = None, other: int = 0): ...

    assert "bool-by-position:dry_run" in _violations(text_flag, False)
    assert "bool-by-position:reverse" in _violations(text_flag, False)
    assert "bool-by-position:dry_run" in _violations(union_flag, False)
    assert _violations(union_flag, False).count("bool-by-position:other") == 0
