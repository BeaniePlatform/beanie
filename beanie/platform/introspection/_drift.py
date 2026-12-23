"""
The drift check of an own image.

An own image holds the real classes of the application, and the admin service
shows its own models. Nothing guards that the two are the same, so both are
described (`describe_models`) and compared here, and every difference is named
in words: which model, which field, what each side has. The comparison reads
only the two descriptions, never a class.

The description is not a guarantee that the behaviour is the same: a default, a
constraint, a validator body or a hook is not in it (see the description). It
says that the same data is read the same way.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from beanie.exceptions import ModelDescriptionError
from beanie.platform.introspection._description import TypeNodeKind

_KIND_NAMES = {
    "pydanticobjectid": "PydanticObjectId",
    "objectid": "ObjectId",
    "datetime": "datetime",
    "decimal": "decimal",
    "decimal128": "Decimal128",
}
_SIDE_KEYS = ("alias", "required", "nullable", "sensitive", "back_link")
_BAD_DESCRIPTION_HINT = (
    "Generate model descriptions with describe_models(...) and avoid "
    "hand-editing the JSON payload."
)


def compare_descriptions(expected: Any, actual: Any) -> list[str]:
    """What differs between what the admin expects and what the image has, as
    sentences (an empty list: the same). `expected` is the description of the
    admin service, `actual` the one the image made of its real classes."""
    for name, side in (("expected", expected), ("actual", actual)):
        if not _is_description(side):
            return [
                f"the {name} description of the models is not a description"
            ]
    if expected["v"] != actual["v"]:
        return [
            f"the admin describes the models in the format {expected['v']} "
            f"and the image in the format {actual['v']}: update the notebook "
            "image so that both are of the same version"
        ]
    if expected["beanie"] != actual["beanie"]:
        return [
            f"the admin service has beanie {expected['beanie']} and the image "
            f"has beanie {actual['beanie']}: update the notebook image so "
            "that both are of the same version"
        ]
    for side_name, side in (("expected", expected), ("actual", actual)):
        _validate_description(side_name, side)
    lines: list[str] = []
    mine = {m["class"]: m for m in expected["models"]}
    theirs = {m["class"]: m for m in actual["models"]}
    for name in sorted(set(mine) | set(theirs)):
        if name not in theirs:
            lines.append(f"{name}: the image has no such model")
        elif name not in mine:
            lines.append(
                f"{name}: the image has a model that the admin does not have"
            )
        else:
            lines += _model(name, mine[name], theirs[name])
    return sorted(lines)


def _is_description(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and "v" in value
        and "beanie" in value
        and isinstance(value.get("models"), list)
        and all(
            isinstance(m, Mapping) and "class" in m for m in value["models"]
        )
    )


def _bad(message: str) -> ModelDescriptionError:
    return ModelDescriptionError(message, hint=_BAD_DESCRIPTION_HINT)


def _validate_description(side_name: str, desc: Mapping[str, Any]) -> None:
    for model in desc["models"]:
        cls_name = model["class"]
        if not isinstance(cls_name, str):
            raise _bad(
                f"{side_name} description: model 'class' must be a string"
            )
        settings = model.get("settings")
        if settings is not None and not isinstance(settings, Mapping):
            raise _bad(
                f"{side_name} model {cls_name}: 'settings' must be a mapping"
            )
        generic = model.get("generic")
        if generic is not None:
            if (
                not isinstance(generic, Mapping)
                or not isinstance(generic.get("origin"), str)
                or not isinstance(generic.get("args"), list)
            ):
                raise _bad(
                    f"{side_name} model {cls_name}: 'generic' must be a "
                    "mapping with string 'origin' and list 'args'"
                )
            for arg in generic["args"]:
                _validate_tree(side_name, f"{cls_name}.generic.args", arg)
        fields = model.get("fields", [])
        if not isinstance(fields, list):
            raise _bad(
                f"{side_name} model {cls_name}: 'fields' must be a list"
            )
        for field in fields:
            if not isinstance(field, Mapping) or not isinstance(
                field.get("name"), str
            ):
                raise _bad(
                    f"{side_name} model {cls_name}: field entry is missing "
                    "string 'name'"
                )
            where = f"{cls_name}.{field['name']}"
            if "type" not in field or not isinstance(field["type"], Mapping):
                raise _bad(
                    f"{side_name} {where}: field is missing a 'type' mapping"
                )
            _validate_tree(side_name, where, field["type"])


def _validate_tree(side_name: str, where: str, tree: Any) -> None:
    if not isinstance(tree, Mapping) or not isinstance(tree.get("k"), str):
        raise _bad(
            f"{side_name} {where}: type node must be a mapping with string 'k'"
        )
    kind = tree["k"]
    if kind in (TypeNodeKind.LIST, TypeNodeKind.SET, TypeNodeKind.VARTUPLE):
        if not isinstance(tree.get("of"), Mapping):
            raise _bad(
                f"{side_name} {where}: {kind} type is missing mapping 'of'"
            )
        _validate_tree(side_name, f"{where}.of", tree["of"])
    elif kind == TypeNodeKind.DICT:
        if not isinstance(tree.get("key"), Mapping):
            raise _bad(
                f"{side_name} {where}: dict type is missing mapping 'key'"
            )
        if not isinstance(tree.get("of"), Mapping):
            raise _bad(
                f"{side_name} {where}: dict type is missing mapping 'of'"
            )
        _validate_tree(side_name, f"{where}.key", tree["key"])
        _validate_tree(side_name, f"{where}.of", tree["of"])
    elif kind in (TypeNodeKind.UNION, TypeNodeKind.TUPLE):
        parts = tree.get("of")
        if not isinstance(parts, list):
            raise _bad(
                f"{side_name} {where}: {kind} type is missing list 'of'"
            )
        for part in parts:
            _validate_tree(side_name, f"{where}.of", part)
    elif kind in (TypeNodeKind.LINK, TypeNodeKind.BACKLINK):
        if not isinstance(tree.get("to"), str):
            raise _bad(
                f"{side_name} {where}: {kind} type is missing string 'to'"
            )
    elif kind in (TypeNodeKind.MODEL, TypeNodeKind.CUSTOM):
        if not isinstance(tree.get("name"), str):
            raise _bad(
                f"{side_name} {where}: {kind} type is missing string 'name'"
            )
    elif kind == TypeNodeKind.ENUM:
        if not isinstance(tree.get("name"), str):
            raise _bad(
                f"{side_name} {where}: enum type is missing string 'name'"
            )
        members = tree.get("members")
        if not isinstance(members, list) or not all(
            isinstance(item, list | tuple) and len(item) == 2
            for item in members
        ):
            raise _bad(
                f"{side_name} {where}: enum type is missing list 'members' "
                "of [name, value] pairs"
            )
        if not isinstance(tree.get("base"), str):
            raise _bad(
                f"{side_name} {where}: enum type is missing string 'base'"
            )
    elif kind == TypeNodeKind.LITERAL:
        if not isinstance(tree.get("of"), list):
            raise _bad(
                f"{side_name} {where}: literal type is missing list 'of'"
            )


def _format_generic(value: Any) -> str:
    if value is None:
        return "None"
    args = ", ".join(_label(arg) for arg in value["args"])
    return f"{value['origin']}[{args}]"


def _model(
    name: str, mine: Mapping[str, Any], theirs: Mapping[str, Any]
) -> list[str]:
    lines: list[str] = []
    for key in ("kind", "collection", "class_id", "class_key", "parent"):
        if mine.get(key) != theirs.get(key):
            lines.append(
                f"{name}: {key} - the admin has {mine.get(key)!r}, "
                f"the image has {theirs.get(key)!r}"
            )
    if mine.get("generic") != theirs.get("generic"):
        lines.append(
            f"{name}: generic - the admin has {_format_generic(mine.get('generic'))}, "
            f"the image has {_format_generic(theirs.get('generic'))}"
        )
    if mine.get("union") != theirs.get("union"):
        lines.append(
            f"{name}: union - the admin has {mine.get('union')!r}, "
            f"the image has {theirs.get('union')!r}"
        )
    mine_settings = mine.get("settings") or {}
    theirs_settings = theirs.get("settings") or {}
    for key in sorted(set(mine_settings) | set(theirs_settings)):
        mine_val = mine_settings.get(key)
        theirs_val = theirs_settings.get(key)
        if mine_val != theirs_val:
            if isinstance(mine_val, Mapping) and isinstance(
                theirs_val, Mapping
            ):
                for sub in sorted(set(mine_val) | set(theirs_val)):
                    if mine_val.get(sub) != theirs_val.get(sub):
                        lines.append(
                            f"{name}: setting {key}.{sub}: the admin has "
                            f"{mine_val.get(sub)}, the image has "
                            f"{theirs_val.get(sub)}"
                        )
            else:
                lines.append(
                    f"{name}: setting {key}: the admin has "
                    f"{mine_val}, the image has {theirs_val}"
                )
    mine_fields = {f["name"]: f for f in mine.get("fields", [])}
    theirs_fields = {f["name"]: f for f in theirs.get("fields", [])}
    for field in sorted(set(mine_fields) | set(theirs_fields)):
        where = f"{name}.{field}"
        if field not in theirs_fields:
            lines.append(f"{where}: the image has no such field")
        elif field not in mine_fields:
            lines.append(
                f"{where}: the image has a field that the admin does not have"
            )
        else:
            lines += _field(where, mine_fields[field], theirs_fields[field])
    return lines


def _field(
    where: str, mine: Mapping[str, Any], theirs: Mapping[str, Any]
) -> list[str]:
    if mine["type"] != theirs["type"]:
        return [
            f"{where}: the admin has {_label(mine['type'])}, the image has "
            f"{_label(theirs['type'])}"
        ]
    lines = []
    for key in _SIDE_KEYS:
        if mine.get(key) != theirs.get(key):
            lines.append(
                f"{where}: {key} - the admin has {mine.get(key)!r}, the "
                f"image has {theirs.get(key)!r}"
            )
    return lines


def _label(tree: Mapping[str, Any]) -> str:
    """A type as a person reads it: `decimal`, `list of int`, `link to Order`."""
    kind = tree.get("k")
    if kind in (TypeNodeKind.LIST, TypeNodeKind.SET, TypeNodeKind.VARTUPLE):
        label = "tuple" if kind == TypeNodeKind.VARTUPLE else str(kind)
        return f"{label} of {_label(tree['of'])}"
    if kind == TypeNodeKind.DICT:
        return f"dict of {_label(tree['key'])} to {_label(tree['of'])}"
    if kind in (TypeNodeKind.UNION, TypeNodeKind.TUPLE):
        return f"{kind} of " + ", ".join(_label(p) for p in tree["of"])
    if kind in (TypeNodeKind.LINK, TypeNodeKind.BACKLINK):
        return f"{kind} to {tree['to']}"
    if kind == TypeNodeKind.MODEL:
        return f"model {tree['name']}"
    if kind == TypeNodeKind.ENUM:
        members = ", ".join(
            f"{member_name}={member_value!r}"
            for member_name, member_value in tree["members"]
        )
        return f"enum {tree['name']} ({tree['base']}: {members})"
    if kind == TypeNodeKind.LITERAL:
        return "one of " + ", ".join(repr(v) for v in tree["of"])
    if kind == TypeNodeKind.CUSTOM:
        return f"the custom type {tree['name']}"
    return _KIND_NAMES.get(str(kind), str(kind))
