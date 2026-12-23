"""
Comparing two schemas into a drift report.

`diff_schemas(expected, observed)` compares what a model or a saved schema
claims (`expected`) with what the data looks like (`observed`). Findings are
ranked by what they mean for real documents:

- error: reading or validating them with the expected schema would fail,
- warning: probably a mistake, or something that will surprise someone,
- info: good to know, harmless.

A scalar in the data is compatible with an expected type when a validation
library in lax mode would accept it (an `int` where a `float` is expected,
a string where an `ObjectId` is expected), never the other way round.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from beanie._codec.types import ACCEPTS
from beanie._odm.fields.indexed import server_index_matches
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._inspector import INDEXES_UNKNOWN_NOTE
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    BsonType,
    CollectionSchema,
    DatabaseSchema,
    EnumType,
    FieldSchema,
    IndexSpec,
    ObjectType,
    Scalar,
    TypeRef,
)


class Severity(StrEnum):
    """How serious a schema drift finding is."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


_RANK: dict[Severity, int] = {
    Severity.INFO: 0,
    Severity.WARNING: 1,
    Severity.ERROR: 2,
}


def _parse_severity(level: str) -> Severity:
    try:
        return Severity(level)
    except ValueError as error:
        valid = ", ".join(s.value for s in Severity)
        raise IntrospectionError(
            f"unknown drift severity {level!r}",
            hint=f"Use one of: {valid}.",
        ) from error


@dataclass(frozen=True, slots=True)
class Drift:
    collection: str
    path: str
    kind: str
    severity: Severity
    message: str


@dataclass(frozen=True, slots=True)
class DriftReport:
    items: tuple[Drift, ...] = ()

    @property
    def max_severity(self) -> Severity | None:
        if not self.items:
            return None
        return max(
            (item.severity for item in self.items), key=_RANK.__getitem__
        )

    def exceeds(self, level: str) -> bool:
        """True when any finding is at least as serious as `level`."""
        threshold = _RANK[_parse_severity(level)]
        return any(_RANK[item.severity] >= threshold for item in self.items)

    def counts(self) -> dict[Severity, int]:
        found = Counter(item.severity for item in self.items)
        return {
            level: found.get(level, 0)
            for level in (Severity.ERROR, Severity.WARNING, Severity.INFO)
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "summary": self.counts(),
            "items": [
                {
                    "collection": i.collection,
                    "path": i.path,
                    "kind": i.kind,
                    "severity": i.severity,
                    "message": i.message,
                }
                for i in self.items
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    def to_text(self) -> str:
        if not self.items:
            return "No differences found.\n"
        lines: list[str] = []
        current: str | None = None
        for item in self.items:
            if item.collection != current:
                current = item.collection
                lines.append(current or "(database)")
            where = item.path or "-"
            lines.append(
                f"  {item.severity:<7} {where}: {item.message}  [{item.kind}]"
            )
        counts = self.counts()
        lines.append("")
        lines.append(
            f"{counts[Severity.ERROR]} errors, "
            f"{counts[Severity.WARNING]} warnings, "
            f"{counts[Severity.INFO]} info"
        )
        return "\n".join(lines) + "\n"


def _percent(value: float) -> str:
    return f"{round(value * 100)}%"


def _join(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name


def _describe(node: TypeRef) -> str:
    if isinstance(node, Scalar):
        return node.bson_type
    if isinstance(node, ObjectType):
        return "object"
    if isinstance(node, ArrayType):
        return "array"
    if isinstance(node, EnumType):
        return BsonType.STRING
    return "any"


_SAME_TYPE: dict[str, str] = {BsonType.LONG: BsonType.INT}


def _accepts_id(expected: Scalar, observed: Scalar) -> bool:
    """Ids are matched exactly: a string is not an ObjectId."""
    same = _SAME_TYPE.get
    return same(expected.bson_type, expected.bson_type) == same(
        observed.bson_type, observed.bson_type
    )


def _accepts(expected: Scalar, observed: Scalar) -> bool:
    if expected.bson_type == BsonType.BIN_DATA:
        names = (
            {BsonType.BIN_DATA, BsonType.STRING}
            if expected.subtype == 4
            else {BsonType.BIN_DATA}
        )
        return observed.bson_type in names
    allowed = ACCEPTS.get(expected.bson_type)
    if allowed is None:
        return expected.bson_type == observed.bson_type
    return observed.bson_type in allowed


class _Differ:
    def __init__(self, collection: str) -> None:
        self.collection = collection
        self.items: list[Drift] = []

    def add(
        self, path: str, kind: str, severity: Severity, message: str
    ) -> None:
        self.items.append(
            Drift(self.collection, path, kind, severity, message)
        )

    # ---------------------------------------------------------- objects

    def object(
        self, expected: ObjectType, observed: ObjectType, path: str
    ) -> None:
        if (
            expected.dynamic_keys is not None
            or observed.dynamic_keys is not None
        ):
            self.maps(expected, observed, path)
            return
        names = {f.name for f in expected.fields} | {
            f.name for f in observed.fields
        }
        for name in sorted(names):
            want, seen = expected.field(name), observed.field(name)
            where = _join(path, name)
            if want is None and seen is not None:
                self.add(
                    where,
                    "field_unexpected",
                    Severity.WARNING,
                    f"found in {_percent(seen.presence)} of documents but "
                    "not defined in the schema",
                )
            elif want is not None and seen is None:
                self.add(
                    where,
                    "field_missing",
                    Severity.ERROR if want.required else Severity.INFO,
                    "never seen in the data"
                    + (
                        ", but the schema requires it" if want.required else ""
                    ),
                )
            elif want is not None and seen is not None:
                self.field(want, seen, where)

    def maps(
        self, expected: ObjectType, observed: ObjectType, path: str
    ) -> None:
        if expected.dynamic_keys is None:
            self.add(
                path,
                "shape_mismatch",
                Severity.WARNING,
                "the data holds a map with many varying keys, the schema "
                "defines fixed fields",
            )
            return
        wanted = expected.dynamic_keys.value_types
        if observed.dynamic_keys is not None:
            seen: Sequence[TypeRef] = observed.dynamic_keys.value_types
        else:
            seen = [t for f in observed.fields for t in f.types]
        self.types(wanted, seen, _join(path, "*"))

    # ----------------------------------------------------------- fields

    def field(self, want: FieldSchema, seen: FieldSchema, path: str) -> None:
        if want.required and seen.presence < 1.0:
            self.add(
                path,
                "required_missing",
                Severity.ERROR,
                f"required, but present in only {_percent(seen.presence)} "
                "of documents",
            )
        accepts_null = want.nullable or any(
            isinstance(t, AnyType) for t in want.types
        )
        if seen.nullable and not accepts_null:
            self.add(
                path,
                "null_unexpected",
                Severity.ERROR,
                "the data contains null, the schema does not allow it",
            )
        allowed, found = want.hints.enum_values, seen.hints.enum_values
        if allowed is not None and found is not None:
            extra = sorted(set(found) - set(allowed))
            if extra:
                self.add(
                    path,
                    "enum_mismatch",
                    Severity.ERROR,
                    "the data has values outside the allowed ones: "
                    + ", ".join(extra),
                )
        self.types(want.types, seen.types, path)

    # ------------------------------------------------------------ types

    def types(
        self,
        expected: Sequence[TypeRef],
        observed: Iterable[TypeRef],
        path: str,
    ) -> None:
        if any(isinstance(t, AnyType) for t in expected):
            return
        expected_scalars = [t for t in expected if isinstance(t, Scalar)]
        expected_objects = [t for t in expected if isinstance(t, ObjectType)]
        expected_arrays = [t for t in expected if isinstance(t, ArrayType)]
        expected_enums = [t for t in expected if isinstance(t, EnumType)]
        allows_text = bool(expected_enums) or any(
            s.bson_type == BsonType.STRING for s in expected_scalars
        )
        wrong: list[str] = []
        for node in observed:
            if isinstance(node, AnyType):
                continue
            if isinstance(node, EnumType):
                if not allows_text:
                    wrong.append(BsonType.STRING)
                elif not any(
                    s.bson_type == BsonType.STRING for s in expected_scalars
                ):
                    self.enum_values(expected_enums, node, path)
                continue
            if isinstance(node, Scalar):
                if node.bson_type == BsonType.NULL:
                    if not any(
                        s.bson_type == BsonType.NULL for s in expected_scalars
                    ):
                        self.add(
                            path,
                            "null_unexpected",
                            Severity.ERROR,
                            "the data contains null, the schema does not "
                            "allow it",
                        )
                elif not any(
                    _accepts(s, node) for s in expected_scalars
                ) and not (
                    expected_enums and node.bson_type == BsonType.STRING
                ):
                    wrong.append(node.bson_type)
            elif isinstance(node, ObjectType):
                if not expected_objects:
                    wrong.append("object")
                else:
                    self.object(
                        self.closest(expected_objects, node), node, path
                    )
            elif isinstance(node, ArrayType):
                if not expected_arrays:
                    wrong.append("array")
                else:
                    items = [t for a in expected_arrays for t in a.items]
                    if items and node.items:
                        self.types(items, node.items, f"{path}[]")
        if wrong:
            self.add(
                path,
                "type_mismatch",
                Severity.ERROR,
                f"the data has {', '.join(sorted(set(wrong)))} but the "
                f"schema expects {', '.join(sorted({_describe(t) for t in expected}))}",
            )

    def enum_values(
        self, expected: Sequence[EnumType], node: EnumType, path: str
    ) -> None:
        listed = {value for kind in expected for value in kind.values}
        extra = sorted(set(node.values) - listed)
        if extra:
            self.add(
                path,
                "enum_value",
                Severity.WARNING,
                "the data has values the schema does not list: "
                + ", ".join(extra),
            )

    @staticmethod
    def closest(
        candidates: Sequence[ObjectType], node: ObjectType
    ) -> ObjectType:
        names = {f.name for f in node.fields}
        return max(
            candidates,
            key=lambda c: len(names & {f.name for f in c.fields}),
        )


def _index_signature(index: IndexSpec) -> tuple[object, ...]:
    return (
        index.keys,
        index.unique,
        index.sparse,
        index.expire_after_seconds,
        index.partial_filter,
        index.collation,
        index.options,
    )


def _declared_document(index: IndexSpec) -> dict[str, Any]:
    """The declared index as `IndexModel.document` has it."""
    document: dict[str, Any] = {
        "name": index.name,
        "key": dict(index.keys),
    }
    if index.unique:
        document["unique"] = True
    if index.sparse:
        document["sparse"] = True
    if index.expire_after_seconds is not None:
        document["expireAfterSeconds"] = index.expire_after_seconds
    if index.partial_filter is not None:
        document["partialFilterExpression"] = json.loads(index.partial_filter)
    if index.collation is not None:
        document["collation"] = json.loads(index.collation)
    if index.options is not None:
        document.update(json.loads(index.options))
    return document


def _server_details(index: IndexSpec) -> dict[str, Any]:
    """The index of the database as an entry of `index_information()`."""
    details = _declared_document(index)
    details["key"] = list(index.keys)
    if any(direction == "text" for _, direction in index.keys):
        # the server names a text index by `_fts`, and the inspector lists
        # its fields in alphabetical order: only the name and the options
        # can be compared, as init_beanie does
        details["key"] = [("_fts", "text"), ("_ftsx", 1)]
    return details


def _same_index(
    expected: CollectionSchema, wanted: IndexSpec, seen: IndexSpec
) -> bool:
    """A claim made from classes is compared by the rule of init_beanie
    (the one in `server_index_matches`); two schemas of data by their
    signature."""
    if expected.source == "model":
        return server_index_matches(
            _declared_document(wanted), seen.name, _server_details(seen)
        )
    return _index_signature(wanted) == _index_signature(seen)


def _diff_indexes(
    differ: _Differ, expected: CollectionSchema, observed: CollectionSchema
) -> None:
    # `_id_` is made by the server for every collection
    wanted = {i.name: i for i in expected.indexes if i.name != "_id_"}
    seen = {i.name: i for i in observed.indexes if i.name != "_id_"}
    for name in sorted(wanted.keys() | seen.keys()):
        if name not in seen:
            differ.add(
                name, "index_missing", Severity.WARNING, "index not found"
            )
        elif name not in wanted:
            differ.add(
                name,
                "index_unexpected",
                Severity.INFO,
                "index not in the schema",
            )
        elif not _same_index(expected, wanted[name], seen[name]):
            differ.add(
                name,
                "index_changed",
                Severity.WARNING,
                "the index exists with different keys or options",
            )


def _diff_collection(
    expected: CollectionSchema, observed: CollectionSchema
) -> list[Drift]:
    differ = _Differ(expected.name)
    if observed.error is not None:
        differ.add(
            "",
            "inspection_failed",
            Severity.ERROR,
            f"could not read it: {observed.error}",
        )
        return differ.items
    if observed.stats is not None and observed.stats.sampled == 0:
        differ.add(
            "",
            "collection_empty",
            Severity.INFO,
            "the collection has no documents",
        )
    else:
        if expected.id_type and observed.id_type:
            wrong = [
                t
                for t in observed.id_type
                if isinstance(t, Scalar)
                and not any(
                    _accepts_id(e, t)
                    for e in expected.id_type
                    if isinstance(e, Scalar)
                )
            ]
            if wrong:
                differ.add(
                    "_id",
                    "id_type_mismatch",
                    Severity.ERROR,
                    "the data uses "
                    + ", ".join(sorted({_describe(t) for t in wrong}))
                    + " ids, the schema expects "
                    + ", ".join(
                        sorted({_describe(t) for t in expected.id_type})
                    ),
                )
        differ.object(expected.root, observed.root, "")
    if INDEXES_UNKNOWN_NOTE not in observed.notes:
        _diff_indexes(differ, expected, observed)
    if expected.validator is not None and (
        observed.validator != expected.validator
    ):
        differ.add(
            "",
            "validator_changed",
            Severity.WARNING,
            "the collection has no validator"
            if observed.validator is None
            else "the validator of the collection is not the one init writes",
        )
    return differ.items


def diff_schemas(
    expected: DatabaseSchema, observed: DatabaseSchema
) -> DriftReport:
    """Compare `observed` (the data) against `expected` (the claim)."""
    items: list[Drift] = []
    wanted = {c.name: c for c in expected.collections}
    seen = {c.name: c for c in observed.collections}
    for name in sorted(wanted.keys() | seen.keys()):
        if name not in seen:
            items.append(
                Drift(
                    name,
                    "",
                    "collection_missing",
                    Severity.WARNING,
                    "the schema has this collection, the database does not",
                )
            )
        elif name not in wanted:
            items.append(
                Drift(
                    name,
                    "",
                    "collection_unexpected",
                    Severity.INFO,
                    "the database has this collection, the schema does not",
                )
            )
        else:
            items.extend(_diff_collection(wanted[name], seen[name]))
    items.sort(key=lambda i: (i.collection, i.path, i.kind))
    return DriftReport(tuple(items))
