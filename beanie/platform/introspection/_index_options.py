"""The options of an index that the IR keeps as one canonical JSON text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from beanie._codec.ejson import from_json_text, to_ejson
from beanie.platform.introspection._ir import IndexSpec, canonical_json

# The keys the IR has a field for, and the keys that are not options.
_OWN = frozenset(
    {
        "v",
        "key",
        "name",
        "ns",
        "background",
        "unique",
        "sparse",
        "expireAfterSeconds",
        "partialFilterExpression",
        "collation",
    }
)
# What the server fills in when nothing was asked: not an option of the user.
_DEFAULTS: dict[str, Any] = {
    "default_language": "english",
    "language_override": "language",
    "hidden": False,
    "textIndexVersion": 3,
    "2dsphereIndexVersion": 3,
}


def _whole(value: Any) -> Any:
    """A whole float as an int: the server returns `min: -100.0` for the
    `min=-100` that a class declares."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {key: _whole(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_whole(item) for item in value]
    return value


def index_options(document: Mapping[str, Any]) -> str | None:
    """
    The options of an index (`weights`, `default_language`, `hidden`,
    `wildcardProjection`, `bits` and so on) as canonical JSON, or None.
    `document` is an entry of `list_indexes()` or an `IndexModel.document`.
    The server defaults are left out, so the same index read from the
    database and declared in a class gives the same text.
    """
    options = {
        key: _whole(value)
        for key, value in document.items()
        if key not in _OWN
        and not (key in _DEFAULTS and _DEFAULTS[key] == value)
    }
    if "weights" in options:
        text_fields = [
            field
            for field, direction in dict(document.get("key", {})).items()
            if direction == "text"
        ]
        weights = dict.fromkeys(text_fields, 1)
        weights.update(options["weights"])
        if all(weight == 1 for weight in weights.values()):
            del options["weights"]
        else:
            options["weights"] = weights
    if not options:
        return None
    return canonical_json(to_ejson(options, typed=True))


def index_spec_options(spec: IndexSpec) -> dict[str, Any]:
    """The keyword options of an `IndexSpec` as decoded Python/BSON values."""
    options: dict[str, Any] = {"name": spec.name}
    if spec.unique:
        options["unique"] = True
    if spec.sparse:
        options["sparse"] = True
    if spec.expire_after_seconds is not None:
        options["expireAfterSeconds"] = spec.expire_after_seconds
    if spec.partial_filter is not None:
        options["partialFilterExpression"] = from_json_text(
            spec.partial_filter
        )
    if spec.collation is not None:
        options["collation"] = from_json_text(spec.collation)
    if spec.options is not None:
        options.update(from_json_text(spec.options))
    return options
