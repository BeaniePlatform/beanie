"""
Inferring a schema from documents.

`CollectionAccumulator` folds documents into counters, one at a time, and
`finalize()` turns the counters into IR nodes. Nothing here talks to
MongoDB (the sampler feeds documents in). Only type counts and bounded
short-string counters for non-sensitive enum/discriminator candidates are
kept, so memory stays bounded by distinct field paths and config limits;
sensitive fields keep no values at all.

Accumulators can be merged, so a long scan can run in batches or in parallel
and a timeout still leaves a usable partial result.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from bson import (
    DBRef,
)
from pydantic import BaseModel, ConfigDict, Field

from beanie._codec.types import kind_of_value
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._heuristics import (
    choose_discriminator,
    detect_format,
    is_sensitive,
)
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    BsonType,
    DiscriminatorHint,
    DynamicKeys,
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
    TypeRef,
)

_KEY_CLASSES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("hex24", re.compile(r"[0-9a-f]{24}"), "^[0-9a-f]{24}$"),
    (
        "uuid",
        re.compile(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        ),
        "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    ),
    ("date", re.compile(r"\d{4}-\d{2}-\d{2}"), "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
    ("digits", re.compile(r"\d+"), "^[0-9]+$"),
)


class InferConfig(BaseModel):
    """
    Limits that keep inference bounded.

    An object with more than `dynamic_key_threshold` distinct keys is treated
    as a map when its keys are, on average, present in fewer than
    `dynamic_presence_threshold` of its occurrences (a stable object with many
    fixed fields is not a map). More than `max_fields_per_object` keys always
    means a map. Set the presence threshold to 0 to disable the soft rule.
    The top-level document is never turned into a map.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_depth: int = Field(default=8, ge=1)
    max_fields_per_object: int = Field(default=500, ge=1)
    dynamic_key_threshold: int = Field(default=50, ge=1)
    dynamic_presence_threshold: float = Field(default=0.3, ge=0.0, le=1.0)

    # names containing any of these (case, `_` and `-` ignored) are sensitive:
    # they keep no value and never become enums or formats. None by default:
    # nothing is hidden by its name unless the person lists it
    sensitive_names: tuple[str, ...] = ()

    # a string field becomes an enum candidate with at most `enum_max_values`
    # distinct values, each at most `enum_max_length` long, in at least
    # `enum_min_count` strings
    detect_enums: bool = True
    enum_max_values: int = Field(default=12, ge=1)
    enum_max_length: int = Field(default=40, ge=1)
    enum_min_count: int = Field(default=50, ge=1)

    # a string field gets a format when at least `format_threshold` of the
    # first `format_max_checked` strings match it, and `format_min_samples`
    # were looked at
    detect_formats: bool = True
    format_min_samples: int = Field(default=5, ge=1)
    format_threshold: float = Field(default=0.95, gt=0.0, le=1.0)
    format_max_checked: int = Field(default=200, ge=1)

    # a top-level string field is reported as the discriminator when its
    # values predict the shape of the document for at least
    # `discriminator_purity` of the documents; at most `max_signatures`
    # different shapes are tracked, which bounds memory
    detect_discriminator: bool = True
    discriminator_purity: float = Field(default=0.9, gt=0.0, le=1.0)
    discriminator_min_documents: int = Field(default=20, ge=1)
    discriminator_min_presence: float = Field(default=0.95, gt=0.0, le=1.0)
    max_signatures: int = Field(default=200, ge=1)


@dataclass(frozen=True, slots=True)
class InferredShape:
    """What inference learned about one collection."""

    root: ObjectType
    id_type: tuple[TypeRef, ...]
    documents: int
    notes: tuple[str, ...]
    discriminator: DiscriminatorHint | None = None


def scalar_type(value: object) -> Scalar:
    """BSON type of a decoded non-container, non-null value."""
    return Scalar(*kind_of_value(value))


def _key_class(key: str) -> str:
    for name, pattern, _ in _KEY_CLASSES:
        if pattern.fullmatch(key):
            return name
    return "other"


class _Context:
    __slots__ = ("config", "notes")

    def __init__(self, config: InferConfig) -> None:
        self.config = config
        self.notes: set[str] = set()


class _ValueAcc:
    """Everything seen at one position: scalars, objects, arrays, nulls."""

    __slots__ = (
        "arr",
        "arrays",
        "count",
        "ctx",
        "distinct",
        "format_checked",
        "format_counts",
        "nulls",
        "obj",
        "path",
        "refs",
        "scalars",
        "sensitive",
        "strings",
        "truncated",
    )

    def __init__(
        self,
        ctx: _Context,
        path: str,
        *,
        sensitive: bool = False,
        track_distinct: bool | None = None,
    ) -> None:
        self.ctx = ctx
        self.path = path
        self.sensitive = sensitive
        self.strings = 0
        should_track = (
            ctx.config.detect_enums
            if track_distinct is None
            else track_distinct
        )
        # distinct short strings seen and how often; None once it is clear
        # the field is not an enum/discriminator (or may not be tracked at all)
        self.distinct: dict[str, int] | None = (
            {} if should_track and not sensitive else None
        )
        self.format_counts: Counter[str] = Counter()
        self.format_checked = 0
        self.count = 0
        self.nulls = 0
        self.scalars: Counter[tuple[str, int | None]] = Counter()
        # targets of the links seen; None as a key is a link out of this database
        self.refs: Counter[str | None] = Counter()
        self.obj: _ObjectAcc | None = None
        self.arr: _ValueAcc | None = None
        self.arrays = 0
        self.truncated = 0

    def add(self, value: Any, depth: int) -> None:
        self.count += 1
        if value is None:
            self.nulls += 1
        elif isinstance(value, Mapping):
            if depth > self.ctx.config.max_depth:
                self._truncate()
                return
            if self.obj is None:
                self.obj = _ObjectAcc(
                    self.ctx, self.path, sensitive=self.sensitive
                )
            self.obj.add(value, depth)
        elif isinstance(value, list | tuple):
            if depth > self.ctx.config.max_depth:
                self._truncate()
                return
            self.arrays += 1
            if self.arr is None:
                self.arr = _ValueAcc(
                    self.ctx, f"{self.path}[]", sensitive=self.sensitive
                )
            for item in value:
                self.arr.add(item, depth + 1)
        else:
            scalar = scalar_type(value)
            self.scalars[scalar.bson_type, scalar.subtype] += 1
            if isinstance(value, DBRef):
                self.refs[
                    None if value.database else str(value.collection)
                ] += 1
            if isinstance(value, str):
                self._observe_string(value)

    def _observe_string(self, value: str) -> None:
        self.strings += 1
        if self.sensitive:
            return
        config = self.ctx.config
        if self.distinct is not None:
            if len(value) > config.enum_max_length:
                self.distinct = None
            else:
                self.distinct[value] = self.distinct.get(value, 0) + 1
                if len(self.distinct) > config.enum_max_values:
                    self.distinct = None
        if config.detect_formats and (
            self.format_checked < config.format_max_checked
        ):
            self.format_checked += 1
            found = detect_format(value)
            if found is not None:
                self.format_counts[found] += 1

    def hints(self) -> Hints:
        config = self.ctx.config
        only_strings = (
            set(self.scalars) == {(BsonType.STRING, None)}
            and self.obj is None
            and self.arr is None
            and not self.truncated
        )
        enum_values = None
        if (
            config.detect_enums
            and only_strings
            and self.distinct
            and self.strings >= config.enum_min_count
        ):
            enum_values = tuple(sorted(self.distinct))
        found_format = None
        if (
            only_strings
            and not self.sensitive
            and self.format_checked >= config.format_min_samples
        ):
            best, matches = (self.format_counts.most_common(1) or [("", 0)])[0]
            if matches / self.format_checked >= config.format_threshold:
                found_format = best
        return Hints(
            enum_values=enum_values,
            ref_collection=self._ref_collection(),
            format=found_format,
            sensitive=self.sensitive,
        )

    def _ref_collection(self) -> str | None:
        """The one collection every value points to, if all are links."""
        if self.arr is not None and not self.scalars and self.obj is None:
            return self.arr._ref_collection()
        if (
            set(self.scalars) == {(BsonType.DB_POINTER, None)}
            and self.obj is None
            and self.arr is None
            and not self.truncated
            and len(self.refs) == 1
        ):
            return next(iter(self.refs))
        return None

    def _truncate(self) -> None:
        self.truncated += 1
        self.ctx.notes.add(
            f"{self.path}: nested deeper than max_depth="
            f"{self.ctx.config.max_depth}, treated as any"
        )

    def merge_from(self, other: _ValueAcc) -> None:
        self.count += other.count
        self.nulls += other.nulls
        self.scalars.update(other.scalars)
        self.refs.update(other.refs)
        self.arrays += other.arrays
        self.truncated += other.truncated
        self.strings += other.strings
        self.format_counts.update(other.format_counts)
        self.format_checked += other.format_checked
        if self.distinct is not None:
            if other.distinct is None:
                self.distinct = None
            else:
                for value, seen in other.distinct.items():
                    self.distinct[value] = self.distinct.get(value, 0) + seen
                if len(self.distinct) > self.ctx.config.enum_max_values:
                    self.distinct = None
        if other.obj is not None:
            if self.obj is None:
                self.obj = _ObjectAcc(
                    self.ctx, self.path, sensitive=self.sensitive
                )
            self.obj.merge_from(other.obj)
        if other.arr is not None:
            if self.arr is None:
                self.arr = _ValueAcc(
                    self.ctx, f"{self.path}[]", sensitive=self.sensitive
                )
            self.arr.merge_from(other.arr)

    def types(self, complete: bool) -> tuple[TypeRef, ...]:
        found: list[TypeRef] = [
            Scalar(bson_type, subtype) for bson_type, subtype in self.scalars
        ]
        if self.obj is not None:
            found.append(self.obj.finalize(complete))
        if self.arrays and self.arr is not None:
            items = list(self.arr.types(complete))
            if self.arr.nulls:
                items.append(Scalar(BsonType.NULL))
            found.append(ArrayType(items=tuple(items)))
        if self.truncated:
            found.append(AnyType())
        return tuple(found)


class _ObjectAcc:
    """Fields of the objects seen at one position, or a map's values."""

    __slots__ = (
        "count",
        "ctx",
        "dynamic",
        "fields",
        "is_root",
        "key_classes",
        "path",
        "sensitive",
    )

    def __init__(
        self,
        ctx: _Context,
        path: str,
        *,
        is_root: bool = False,
        sensitive: bool = False,
    ) -> None:
        self.ctx = ctx
        self.path = path
        self.is_root = is_root
        self.sensitive = sensitive
        self.count = 0
        self.fields: dict[str, _ValueAcc] = {}
        self.dynamic: _ValueAcc | None = None
        self.key_classes: Counter[str] = Counter()

    def _child_path(self, key: str) -> str:
        return f"{self.path}.{key}" if self.path else key

    def _child(self, key: str) -> _ValueAcc:
        sensitive = self.sensitive or is_sensitive(
            key, self.ctx.config.sensitive_names
        )
        track_distinct = not sensitive and (
            self.ctx.config.detect_enums
            or (self.is_root and self.ctx.config.detect_discriminator)
        )
        return _ValueAcc(
            self.ctx,
            self._child_path(key),
            sensitive=sensitive,
            track_distinct=track_distinct,
        )

    def add(self, document: Mapping[Any, Any], depth: int) -> None:
        self.count += 1
        for raw_key, value in document.items():
            key = raw_key if isinstance(raw_key, str) else str(raw_key)
            if self.dynamic is not None:
                self.key_classes[_key_class(key)] += 1
                self.dynamic.add(value, depth + 1)
                continue
            acc = self.fields.get(key)
            if acc is None:
                if self._at_field_limit():
                    self._note_field_limit()
                    continue
                acc = self.fields[key] = self._child(key)
                acc.add(value, depth + 1)
                self._maybe_collapse()
                continue
            acc.add(value, depth + 1)

    def _at_field_limit(self) -> bool:
        return self.is_root and len(self.fields) >= (
            self.ctx.config.max_fields_per_object
        )

    def _note_field_limit(self) -> None:
        self.ctx.notes.add(
            f"more than {self.ctx.config.max_fields_per_object} top-level "
            "fields, the rest were ignored"
        )

    def _maybe_collapse(self) -> None:
        if self.is_root:
            return
        config = self.ctx.config
        distinct = len(self.fields)
        if distinct > config.max_fields_per_object:
            self._collapse()
        elif distinct > config.dynamic_key_threshold:
            occurrences = sum(acc.count for acc in self.fields.values())
            mean_presence = occurrences / (distinct * self.count)
            if mean_presence < config.dynamic_presence_threshold:
                self._collapse()

    def _collapse(self) -> None:
        dynamic = _ValueAcc(
            self.ctx, f"{self.path}.*", sensitive=self.sensitive
        )
        for key, acc in self.fields.items():
            dynamic.merge_from(acc)
            self.key_classes[_key_class(key)] += 1
        self.fields = {}
        self.dynamic = dynamic
        self.ctx.notes.add(
            f"{self.path or '$'}: many varying keys, treated as a map"
        )

    def merge_from(self, other: _ObjectAcc) -> None:
        self.count += other.count
        self.key_classes.update(other.key_classes)
        if other.dynamic is not None:
            if self.dynamic is None:
                self._collapse()
            if self.dynamic is None:
                raise IntrospectionError(
                    "the dynamic keys of a field were not collapsed",
                    hint="This is a bug in Beanie: report it.",
                )
            self.dynamic.merge_from(other.dynamic)
        for key, acc in other.fields.items():
            if self.dynamic is not None:
                self.key_classes[_key_class(key)] += 1
                self.dynamic.merge_from(acc)
                continue
            mine = self.fields.get(key)
            if mine is None:
                if self._at_field_limit():
                    self._note_field_limit()
                    continue
                mine = self.fields[key] = self._child(key)
            mine.merge_from(acc)
        if self.dynamic is None:
            self._maybe_collapse()

    def finalize(
        self, complete: bool, exclude: frozenset[str] = frozenset()
    ) -> ObjectType:
        if self.dynamic is not None:
            return ObjectType(
                fields=(),
                dynamic_keys=DynamicKeys(
                    key_pattern=self._key_pattern(),
                    value_types=self.dynamic.types(complete),
                ),
            )
        fields = []
        for name, acc in self.fields.items():
            if name in exclude:
                continue
            types = acc.types(complete) or (AnyType(),)
            always_present = acc.count == self.count
            presence = acc.count / self.count if self.count else 1.0
            fields.append(
                FieldSchema(
                    name=name,
                    types=types,
                    presence=presence,
                    required=complete and always_present and acc.nulls == 0,
                    nullable=acc.nulls > 0,
                    hints=acc.hints(),
                )
            )
        return ObjectType(fields=tuple(fields))

    def _key_pattern(self) -> str | None:
        total = sum(self.key_classes.values())
        for name, _, pattern in _KEY_CLASSES:
            if total and self.key_classes[name] == total:
                return pattern
        return None


class CollectionAccumulator:
    """Folds the documents of one collection into a schema."""

    def __init__(self, config: InferConfig | None = None) -> None:
        self._config = config or InferConfig()
        self._ctx = _Context(self._config)
        self._root = _ObjectAcc(self._ctx, "", is_root=True)
        # shape (sorted field names) -> how often each (field, value) of the
        # still-possible discriminator fields was seen in documents of it
        self._signatures: dict[tuple[str, ...], Counter[tuple[str, str]]] = {}

    @property
    def documents(self) -> int:
        return self._root.count

    def add(self, document: Mapping[str, Any]) -> None:
        self._root.add(document, 0)
        if self._config.detect_discriminator:
            self._track_signature(document)

    def _track_signature(self, document: Mapping[str, Any]) -> None:
        signature = tuple(sorted(str(key) for key in document))
        pairs = self._signatures.get(signature)
        if pairs is None:
            if len(self._signatures) >= self._config.max_signatures:
                return
            pairs = self._signatures[signature] = Counter()
        for key, value in document.items():
            if type(value) is str:
                acc = self._root.fields.get(str(key))
                if acc is not None and acc.distinct is not None:
                    pairs[str(key), value] += 1

    def add_many(self, documents: Iterable[Mapping[str, Any]]) -> None:
        for document in documents:
            self.add(document)

    def merge(self, other: CollectionAccumulator) -> None:
        """Fold another accumulator in. `other` is left untouched."""
        if other._config != self._config:
            raise IntrospectionError(
                "cannot merge accumulators with different configs",
                hint="Merge accumulators that were made with the same InferConfig.",
            )
        self._ctx.notes.update(other._ctx.notes)
        self._root.merge_from(other._root)
        for signature, pairs in other._signatures.items():
            mine = self._signatures.get(signature)
            if mine is None:
                if len(self._signatures) >= self._config.max_signatures:
                    continue
                mine = self._signatures[signature] = Counter()
            mine.update(pairs)

    def _discriminator(self) -> DiscriminatorHint | None:
        config = self._config
        root = self._root
        if (
            not config.detect_discriminator
            or root.count < config.discriminator_min_documents
        ):
            return None
        candidates: dict[str, tuple[str, ...]] = {}
        for name, acc in root.fields.items():
            if (
                name == "_id"
                or acc.sensitive
                or not acc.distinct
                or len(acc.distinct) < 2
                or set(acc.scalars) != {(BsonType.STRING, None)}
                or acc.obj is not None
                or acc.arr is not None
                or acc.count / root.count < config.discriminator_min_presence
            ):
                continue
            candidates[name] = tuple(sorted(acc.distinct))
        return choose_discriminator(
            candidates, self._signatures, purity=config.discriminator_purity
        )

    def finalize(self, *, complete: bool = False) -> InferredShape:
        """
        Build the IR for what was seen.

        `complete` says the documents are the whole collection, which is what
        allows a field present in every one of them to be marked required.
        """
        id_acc = self._root.fields.get("_id")
        id_type = id_acc.types(complete) if id_acc is not None else ()
        root = self._root.finalize(complete, exclude=frozenset({"_id"}))
        return InferredShape(
            root=root,
            id_type=id_type,
            documents=self._root.count,
            notes=tuple(sorted(self._ctx.notes)),
            discriminator=self._discriminator(),
        )
