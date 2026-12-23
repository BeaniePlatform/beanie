from collections.abc import Callable, Iterable, Mapping
from typing import Any

class Snapshot:
    """A document kept in its stored form, to be compared with another."""

    @staticmethod
    def from_dict(value: dict[Any, Any], /) -> Snapshot: ...
    def to_dict(self) -> Any: ...
    def equals(self, other: Snapshot, /) -> bool: ...
    def changes(
        self,
        new: Snapshot,
        replace_objects: bool = False,
        report: bool = False,
    ) -> dict[str, Any]: ...
    def removed_keys(self, new: Snapshot, /) -> list[str]: ...
    def differing(self, new: Snapshot, paths: Iterable[str]) -> list[int]: ...
    def __len__(self) -> int: ...
    def __copy__(self) -> Snapshot: ...
    def __deepcopy__(self, memo: Any, /) -> Snapshot: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Encoder:
    """The encoder, made once by the Python side. `rows` is the table of
    scalar types as (type, action, argument); `classes` names the classes
    the module has to know (document, model, root_model, mapping, iterable,
    enum, link, datetime, is_dataclass, fields); `describe` gives the
    description of a Document class."""

    def __init__(
        self,
        rows: Iterable[tuple[type, str, Any]],
        classes: dict[str, Any],
        describe: Callable[[type], tuple[Any, ...]],
        invalid_model: Any = None,
        too_deep: Any = None,
    ) -> None: ...
    def encode(
        self,
        value: Any,
        custom: Mapping[Any, Callable[[Any], Any]] | None = None,
        to_db: bool = False,
        keep_nulls: bool = True,
    ) -> Any: ...
    def dump(
        self,
        document: Any,
        exclude: Any = None,
        keep_nulls: bool = True,
    ) -> dict[str, Any]: ...
    def snapshot(self, document: Any, keep_nulls: bool) -> Snapshot: ...

__version__: str

def decimal128_to_decimal(value: Any, /) -> Any: ...
def set_snapshot_errors(
    invalid_model: Any = None, too_deep: Any = None
) -> None: ...
def count_callbacks(enabled: bool, /) -> None: ...
def callback_count() -> int: ...
def reset_callback_count() -> None: ...

class DecodeFallback(Exception): ...

class Decoder:
    """`classes` holds object_id, typed_object_id, decimal,
    decimal128_from_bid, datetime, dbref and int64; and, optionally,
    binary, timestamp, regex and code (`bson.Binary`, `bson.Timestamp`,
    `bson.Regex`, `bson.Code`): a type whose class is missing raises
    `DecodeFallback`, except bytes (a binary of subtype 0), which need no
    class."""

    def __init__(self, plan: Any, classes: dict[str, Any]) -> None: ...
    def decode(self, data: bytes) -> dict[str, Any]: ...

class PlanError(ValueError):
    """A path that the field plan refuses. `args` is (code, message); the
    code is one of unknown_name, underscore, attr_on_dict, key_on_field,
    key_needs_dict, no_fields, pos_needs_list, unknown_class."""

class Resolution:
    """The answer of `FieldPlan.resolve`."""

    stored_path: str
    is_link: bool
    kind: str
    model: str | None
    keys_left: int

class FieldPlan:
    """The field plan of the models of one init_beanie call (#614). The
    description is `{class_key: {"extra": bool, "fields": [(name, stored,
    shape)], "meta": {name: key}}}` and a shape is a tuple: ("plain",),
    ("any",), ("free",), ("model", key), ("link", key), ("backlink", key),
    ("list", shape), ("dict", shape) or ("union", [shapes])."""

    def __init__(self, description: dict[str, Any], /) -> None: ...
    def resolve(
        self, class_key: str, segments: Iterable[tuple[str, Any]], /
    ) -> Resolution: ...
    def names_at(
        self, class_key: str, segments: Iterable[tuple[str, Any]], /
    ) -> list[str]: ...
    def meta_key(self, class_key: str, name: str, /) -> str: ...
    def resolve_key(
        self, class_key: str, text: str, fetch_links: bool = False, /
    ) -> str: ...
    def has_class(self, class_key: str, /) -> bool: ...
