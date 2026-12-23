"""
The logic of editing a document, apart from the pages.

A document offers one editor per top-level field; what the user changed
becomes a small update (`$set` of those fields only), so every other field,
including the ones the user cannot see, is never written. The update is
guarded by the old values of the fields it changes.
"""

from __future__ import annotations

import copy
import datetime as dt
import enum
import json
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin
from urllib.parse import quote

from bson import Decimal128, Int64, ObjectId
from bson.dbref import DBRef
from bson.errors import BSONError, InvalidId
from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from beanie._cells import describe
from beanie._codec.ejson import from_json_text, to_ejson
from beanie._codec.ids import id_text, is_uuid_binary, replace_dbref_id
from beanie._odm.utils.error_text import with_hint
from beanie._odm.utils.field_shapes import model_class_of, stored_key
from beanie.exceptions import (
    AccessError,
    FormError,
    UnknownClassValueError,
    UsageError,
)
from beanie.exceptions._admin import FilterError
from beanie.platform.admin._browse import (
    MAX_OUTLINE_DEPTH,
    MAX_OUTLINE_ITEMS,
    MAX_OUTLINE_NODES,
    IdTypes,
    id_value,
    uuid_value,
)
from beanie.platform.admin._models import Declared, declared_fields
from beanie.platform.admin._numbers import is_plain_number
from beanie.platform.introspection._ir import (
    ArrayType,
    EnumType,
    FieldSchema,
    ObjectType,
    Scalar,
)

LONG_TEXT = 80


@dataclass(frozen=True, slots=True)
class FieldForm:
    """One field of a document as an editor offers it."""

    name: str
    type: str
    kind: str
    widget: str  # text, textarea, bool, json or locked
    value: str = ""
    note: str = ""
    nullable: bool = False
    null: bool = False  # the model reads a null here (a null, or no field)


@dataclass(slots=True)
class Changes:
    """What the user changed, and what could not be read."""

    set: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    field_errors: list[dict[str, str]] = field(default_factory=list)

    def empty(self) -> bool:
        return not self.set


def lines(text: str) -> str:
    """A text with one kind of line ending: what a browser sends back for a
    textarea is always CRLF, whatever the database holds."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def document_json(value: Any) -> str:
    """A value as Extended JSON text that reads back as the same types (a
    long stays a long)."""
    return json.dumps(
        to_ejson(value, typed=True, longs=True),
        indent=2,
        ensure_ascii=False,
    )


def _tz_offset(value: dt.datetime) -> str:
    """Format a datetime's UTC offset as ±HH:MM, or '' for naive datetimes."""
    offset = value.utcoffset()
    if offset is None:
        return ""
    total = int(offset.total_seconds())
    sign = "-" if total < 0 else "+"
    hours, minutes = divmod(abs(total) // 60, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def field_text(value: Any) -> str:
    """The text a value has in an editor."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S")
        # the milliseconds a database keeps, so an editor can write them back
        millis = value.microsecond // 1000
        base = f"{text}.{millis:03d}" if millis else text
        offset = _tz_offset(value)
        return f"{base}{offset}" if offset else base
    if isinstance(value, Decimal128):
        return str(value.to_decimal())
    if isinstance(value, DBRef):
        return id_text(value.id)
    if is_uuid_binary(value):
        return id_text(value)
    if value is None or isinstance(value, Mapping | list | tuple):
        return document_json(value)
    return str(value)


def _widget(declared: Declared | None) -> str:
    """How a value that is null or missing is written: by the type the model
    declares, else as JSON."""
    if declared is None or declared.kind is None:
        return "json"
    if declared.kind == "bool":
        return "bool"
    if declared.kind == "date":
        return "datetime"
    return "text"


def _field_form(
    name: str,
    value: Any,
    meta: Declared | None,
) -> FieldForm:
    """Build one editable `FieldForm` for a present value at top-level or nested path."""
    cell = describe(value)
    nullable = meta is not None and meta.nullable
    if cell.type not in _EDITABLE:
        return FieldForm(
            name,
            cell.type,
            cell.kind,
            "locked",
            cell.text,
            "cannot be edited here",
        )
    if isinstance(value, bool):
        return FieldForm(
            name,
            cell.type,
            cell.kind,
            "bool",
            field_text(value),
            nullable=nullable,
        )
    if value is None and meta is not None and meta.kind is not None:
        return FieldForm(
            name,
            meta.kind,
            cell.kind,
            _widget(meta),
            "",
            nullable=True,
            null=True,
        )
    if value is None or isinstance(value, Mapping | list | tuple):
        return FieldForm(
            name,
            cell.type,
            cell.kind,
            "json",
            field_text(value),
            nullable=nullable,
            null=value is None,
        )
    if isinstance(value, dt.datetime):
        return FieldForm(
            name,
            cell.type,
            cell.kind,
            "datetime",
            field_text(value),
            nullable=nullable,
        )
    text = field_text(value)
    wide = "\n" in text or "\r" in text or len(text) > LONG_TEXT
    return FieldForm(
        name,
        cell.type,
        cell.kind,
        "textarea" if wide else "text",
        text,
        nullable=nullable,
    )


def fields_for_edit(
    document: Mapping[str, Any],
    locked: Collection[str] = (),
    omit: Collection[str] = (),
    declared: Mapping[str, Declared] | None = None,
) -> list[FieldForm]:
    """
    The editors: what each field is and how it can be changed. A `locked` field
    is shown but cannot be changed, an `omit`ted one is not shown at all. A
    field the model declares and the document does not have is a row with an
    empty value, so it can be filled in.
    """
    declared = declared or {}
    rows: list[FieldForm] = []
    for name, value in document.items():
        if name in omit:
            continue
        cell = describe(value)
        meta = declared.get(name)
        if name in locked and name != "_id":
            rows.append(
                FieldForm(
                    name,
                    cell.type,
                    cell.kind,
                    "locked",
                    cell.text,
                    "read only here",
                )
            )
        elif name == "_id":
            rows.append(
                FieldForm(
                    name,
                    cell.type,
                    cell.kind,
                    "locked",
                    field_text(value),
                    "the id cannot be changed",
                )
            )
        else:
            rows.append(_field_form(name, value, meta))
    for name, meta in declared.items():
        if name == "_id" or name in document or name in omit:
            continue
        if name in locked:
            continue
        rows.append(
            FieldForm(
                name,
                meta.kind or "any",
                "neutral",
                _widget(meta),
                "",
                "not in the document yet",
                nullable=True,
                null=True,
            )
        )
    return rows


_EDITABLE = frozenset(
    {
        "string",
        "int",
        "long",
        "double",
        "bool",
        "Decimal128",
        "date",
        "ObjectId",
        "uuid",
        "DBRef",
        "null",
        "object",
        "array",
    }
)


def _kind_of(original: Any) -> str | None:
    """The type of a value the page holds, as a model names it (`None` for a
    null, a missing value or one that is read as JSON)."""
    if isinstance(original, bool):
        return "bool"
    if isinstance(original, Int64):
        return "long"
    if is_uuid_binary(original):
        return "uuid"
    for types, kind in _KINDS:
        if isinstance(original, types):
            return kind
    return None


_KINDS: tuple[tuple[type | tuple[type, ...], str], ...] = (
    (int, "int"),
    (float, "double"),
    (Decimal128, "decimal"),
    (dt.datetime, "date"),
    (ObjectId, "objectId"),
    (DBRef, "dbPointer"),
    (str, "string"),
)


def _parse_like(original: Any, text: str, declared: Declared | None) -> Any:
    """The new value, of the same type as the old one; a null or missing value
    takes the type the model declares. A blank text is the empty text of a
    text field; a null is only set by the null control (`parse_changes`)."""
    kind = _kind_of(original) or (declared.kind if declared else None)
    if kind == "bool":
        if text not in ("true", "false"):
            raise FormError(
                "choose true or false", hint="Choose true or false."
            )
        return text == "true"
    if kind == "long":
        return Int64(_whole(text))
    if kind == "int":
        return _whole(text)
    if kind == "double":
        return _finite(text)
    if kind == "decimal":
        return Decimal128(_plain(text))
    if kind == "date":
        moment = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            return moment
        if isinstance(original, dt.datetime):
            return (
                moment.replace(tzinfo=original.tzinfo)
                if original.tzinfo is not None
                else moment
            )
        return moment.replace(tzinfo=dt.UTC)
    if kind == "objectId":
        return ObjectId(text)
    if kind == "uuid":
        return uuid_value(text)
    if kind == "dbPointer":
        return _link(original, text, declared)
    if kind == "string":
        return text
    return from_json_text(text)


def _link(original: Any, text: str, declared: Declared | None) -> DBRef:
    """A link to the document with this id, in the collection the old link
    pointed at (or the model's target for a link that is not set)."""
    if declared is None or declared.target_id is None:
        raise FormError(
            "the model of the link target is not in the panel",
            hint="Add the model of the target to the panel to change a link.",
        )
    new = id_value(text.strip(), declared.target_id)
    if isinstance(original, DBRef):
        return replace_dbref_id(original, new)
    return DBRef(declared.target or "", new)


def _plain(text: str) -> str:
    """The text of a number in the plain form, else `UsageError`."""
    if not is_plain_number(text):
        raise UsageError(
            "not a valid number",
            hint="Use a plain number without underscores, spaces, or "
            "special values.",
        )
    return text


def _whole(text: str) -> int:
    """An integer of the 64 bit range from digits with an optional minus."""
    number = int(_plain(text))
    if not -(2**63) <= number < 2**63:
        raise FormError(
            "the number does not fit in 64 bits",
            hint="Use a whole number from -9223372036854775808 to "
            "9223372036854775807.",
        )
    return number


def _finite(text: str) -> float:
    number = float(_plain(text))
    if not math.isfinite(number):
        raise UsageError(
            "not a finite number",
            hint="Use a finite decimal number, not inf or nan.",
        )
    return number


def parse_field_change(
    row: FieldForm,
    original: Any,
    raw: str | None,
    ticked: bool,
    meta: Declared | None,
    changes: Changes,
) -> None:
    """Parse one field's submitted text/null flag into `changes`."""
    name = row.name
    if ticked and not row.null:
        changes.set[name] = None
        return
    if raw is None or (ticked and lines(raw) == lines(row.value)):
        return  # a null kept; a text typed over a null is read below
    text_field = _text_field(original, meta)
    if row.nullable and raw.strip() == "" and not text_field:
        return  # a blank is never a null; only the control sets one
    if lines(raw) == lines(row.value) and not (row.null and text_field):
        return
    try:
        changes.set[name] = _parse_like(original, lines(raw), meta)
    except (
        ValueError,
        ArithmeticError,
        InvalidId,
        TypeError,
        AccessError,
        FormError,
        FilterError,
    ) as error:
        message, hint = _reason_parts(error, original, meta)
        full_text = (
            with_hint(error)
            if isinstance(error, FormError | AccessError | FilterError)
            else message
        )
        changes.errors.append(f"{name}: {full_text}")
        changes.field_errors.append(
            {
                "field": name,
                "path": name,
                "message": message,
                "hint": hint,
            }
        )


def parse_changes(
    document: Mapping[str, Any],
    form: Mapping[str, str],
    locked: Collection[str] = (),
    omit: Collection[str] = (),
    declared: Mapping[str, Declared] | None = None,
) -> Changes:
    """What differs between the sent texts (`f_NAME`, `null_NAME`) and the document."""
    changes = Changes()
    declared = declared or {}
    for row in fields_for_edit(document, locked, omit, declared):
        if row.widget == "locked":
            continue
        name = row.name
        parse_field_change(
            row,
            document.get(name),
            form.get(f"f_{name}"),
            row.nullable and form.get(f"null_{name}") == "on",
            declared.get(name),
            changes,
        )
    return changes


def _text_field(original: Any, declared: Declared | None) -> bool:
    """Whether the editor reads this field as a text."""
    return (_kind_of(original) or (declared.kind if declared else None)) == (
        "string"
    )


def _reason_parts(
    error: Exception, original: Any, declared: Declared | None
) -> tuple[str, str]:
    """Why a text does not fit a field, as `(message, hint)`."""
    if isinstance(error, InvalidId):
        return (
            "not a valid ObjectId (24 hex characters)",
            "Enter a 24-character hexadecimal ObjectId.",
        )
    if isinstance(error, FormError | AccessError | FilterError):
        return error.message or str(error), error.beanie_hint or ""
    kind = _kind_of(original) or (declared.kind if declared else None)
    clear_msg = (
        ". To clear the field, tick Set to null."
        if declared is not None and declared.nullable
        else ""
    )
    clear_hint = (
        " To clear the field, tick Set to null."
        if declared is not None and declared.nullable
        else ""
    )
    if isinstance(error, ValueError | ArithmeticError) and kind in (
        "int",
        "long",
        "double",
        "decimal",
    ):
        return (
            "not a valid number" + clear_msg,
            "Enter a valid number." + clear_hint,
        )
    if isinstance(error, ValueError) and kind == "date":
        return (
            "not a valid date, write it as YYYY-MM-DD HH:MM:SS" + clear_msg,
            "Write the date as YYYY-MM-DD HH:MM:SS (with optional timezone offset)."
            + clear_hint,
        )
    return (
        str(error) or type(error).__name__,
        "Enter a valid value for this field." + clear_hint,
    )


def read_json(text: str) -> Any:
    """Extended JSON typed on the new document page. Text that is not JSON is a `FormError` with
    a hint (the parser raises a plain ValueError that says nothing to do)."""
    try:
        return from_json_text(text)
    except (ValueError, BSONError, AccessError) as error:
        raise FormError(
            f"the text is not JSON: {error}",
            hint="Write the document as JSON, for example "
            '{"name": "a"}, with the names in double quotes.',
        ) from error


_READ_AS_SCALARS = frozenset(
    {
        "string",
        "int",
        "long",
        "double",
        "decimal",
        "bool",
        "date",
        "objectId",
        "uuid",
        "dbPointer",
    }
)


def is_canonical_index(part: str) -> bool:
    """Whether `part` is a canonical non-negative integer array index."""
    return part == "0" or (
        part.isascii() and part.isdigit() and not part.startswith("0")
    )


def resolve_path(document: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve an exact dot-path through dicts and lists (`(found, value)`)."""
    if not path:
        return False, None
    parts = path.split(".")
    if any(not p or p.startswith("$") for p in parts):
        return False, None
    current: Any = document
    for part in parts:
        if isinstance(current, Mapping):
            if part not in current:
                return False, None
            current = current[part]
        elif isinstance(current, list | tuple) and is_canonical_index(part):
            idx = int(part)
            if idx >= len(current):
                return False, None
            current = current[idx]
        else:
            return False, None
    return True, current


def _declared_from_types(
    types: Sequence[Any],
    nullable: bool,
    ref_collection: str | None,
    ids: IdTypes,
) -> Declared:
    non_null = [
        t
        for t in types
        if not (isinstance(t, Scalar) and t.bson_type == "null")
    ]
    kind: str | None = None
    if len(non_null) == 1 and isinstance(non_null[0], Scalar):
        only = non_null[0]
        named = str(only.bson_type)
        if named == "binData" and only.subtype == 4:
            named = "uuid"
        kind = named if named in _READ_AS_SCALARS else None
    target = ref_collection if kind == "dbPointer" else None
    return Declared(
        kind,
        nullable,
        target,
        FieldSchema("_id", target_types)
        if (target_types := ids.get(target or ""))
        else None,
    )


def _unwrap_list_annotation(annotation: Any) -> Any:
    """Return the element annotation of `list[T]` / `Sequence[T]` (unwrapping Optional)."""
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        for arg in get_args(annotation):
            if arg is not type(None):
                inner = _unwrap_list_annotation(arg)
                if inner is not None:
                    return inner
        return None
    if origin in (list, tuple, Sequence):
        args = get_args(annotation)
        return args[0] if args else None
    return None


def _annotation_at_path(
    view: Any, document: Mapping[str, Any], parts: Sequence[str]
) -> Any:
    """Walk Pydantic annotations along `parts` to find the leaf annotation."""
    if view is None:
        return None
    try:
        current_model: type[BaseModel] | None = view.model_of(document)
    except UnknownClassValueError:
        return None
    annotation: Any = None
    for part in parts:
        if current_model is not None:
            matched = None
            for key, info in current_model.model_fields.items():
                if stored_key(key, info.alias) == part:
                    matched = info.annotation
                    break
            if matched is None:
                return None
            annotation = matched
            current_model = model_class_of(annotation)
        elif is_canonical_index(part):
            elem = _unwrap_list_annotation(annotation)
            if elem is None:
                return None
            annotation = elem
            current_model = model_class_of(annotation)
        else:
            return None
    return annotation


def declared_at_path(
    view: Any,
    document: Mapping[str, Any],
    path: str,
    ids: IdTypes,
) -> tuple[Declared | None, list[str], bool]:
    """Return `(Declared | None, choices, is_sensitive)` for a nested dot-path."""
    if view is None:
        return None, [], False
    parts = path.split(".")
    ann = _annotation_at_path(view, document, parts)
    ann_choices = _annotation_choices(ann) if ann is not None else []
    root = getattr(view.schema, "root", None)
    if not isinstance(root, ObjectType):
        return None, ann_choices, False

    cur_types: tuple[Any, ...] = (root,)
    cur_field: FieldSchema | None = None
    sensitive = False
    for part in parts:
        matched_field: FieldSchema | None = None
        for t in cur_types:
            if isinstance(t, ObjectType):
                for f in t.fields:
                    if f.name == part:
                        matched_field = f
                        break
            if matched_field is not None:
                break
        if matched_field is not None:
            if matched_field.hints.sensitive:
                sensitive = True
            cur_field = matched_field
            cur_types = matched_field.types
            continue
        if is_canonical_index(part):
            elem_types: list[Any] = []
            for t in cur_types:
                if isinstance(t, ArrayType):
                    elem_types.extend(t.items)
            if elem_types:
                cur_field = None
                cur_types = tuple(elem_types)
                continue
        return None, ann_choices, sensitive

    if cur_field is not None:
        schema_choices = list(cur_field.hints.enum_values or ())
        for kind in cur_field.types:
            if isinstance(kind, EnumType):
                schema_choices.extend(kind.values)
        choices = list(dict.fromkeys([*ann_choices, *schema_choices]))
        return (
            _declared_from_types(
                cur_field.types,
                cur_field.nullable,
                cur_field.hints.ref_collection,
                ids,
            ),
            choices,
            sensitive,
        )
    elem_nullable = any(
        isinstance(t, Scalar) and t.bson_type == "null" for t in cur_types
    )
    elem_choices = list(ann_choices)
    for kind in cur_types:
        if isinstance(kind, EnumType):
            elem_choices.extend(kind.values)
    return (
        _declared_from_types(cur_types, elem_nullable, None, ids),
        list(dict.fromkeys(elem_choices)),
        sensitive,
    )


def nested_field_info(
    document: Mapping[str, Any],
    path: str,
    locked: Collection[str],
    omit: Collection[str],
    view: Any,
    ids: IdTypes,
) -> tuple[FieldForm, Any, Declared | None] | None:
    """Resolve an editable nested dot-path to `(FieldForm, value, Declared)` or `None`."""
    parts = path.split(".")
    if len(parts) < 2:
        return None
    top = parts[0]
    if top == "_id" or top in locked or top in omit:
        return None
    if any(not p or p.startswith("$") for p in parts):
        return None
    found, value = resolve_path(document, path)
    if not found:
        return None
    meta, _, sensitive = declared_at_path(view, document, path, ids)
    if sensitive:
        return None
    row = _field_form(path, value, meta)
    if row.widget == "locked":
        return None
    return row, value, meta


def apply_nested_changes(
    document: Mapping[str, Any], updates: Mapping[str, Any]
) -> dict[str, Any]:
    """Return a copy of `document` with top-level and dotted-path updates applied."""
    result = dict(document)
    cloned: set[str] = set()
    for path, value in updates.items():
        if "." not in path:
            result[path] = value
            continue
        parts = path.split(".")
        top = parts[0]
        if top not in cloned:
            result[top] = copy.deepcopy(result[top])
            cloned.add(top)
        target: Any = result[top]
        for step in parts[1:-1]:
            target = (
                target[int(step)] if isinstance(target, list) else target[step]
            )
        leaf = parts[-1]
        if isinstance(target, list):
            target[int(leaf)] = value
        else:
            target[leaf] = value
    return result


def top_level_updates(
    document: Mapping[str, Any], updates: Mapping[str, Any]
) -> dict[str, Any]:
    """Collapse top-level and dotted-path updates into top-level values for `service.change`."""
    if not any("." in k for k in updates):
        return dict(updates)
    merged = apply_nested_changes(document, updates)
    tops = {k.split(".", 1)[0] for k in updates}
    return {top: merged[top] for top in tops}


def guard_filter(
    document: Mapping[str, Any], values: Mapping[str, Any]
) -> dict[str, Any]:
    """
    The filter of the write: this document, still holding the old values of
    the fields that are about to change. If someone changed one of them since
    the page was read, nothing matches and nothing is written.
    """
    guard: dict[str, Any] = {"_id": document["_id"]}
    for name in values:
        top = name.split(".", 1)[0]
        guard[top] = document.get(top, {"$exists": False})
    return guard


def enum_options(root: Any) -> dict[str, list[str]]:
    """The values the model allows a text field, by field name."""
    found: dict[str, list[str]] = {}
    for item in root.fields:
        values: list[str] = list(item.hints.enum_values or ())
        for kind in item.types:
            if isinstance(kind, EnumType):
                values.extend(kind.values)
        if values:
            found[item.name] = sorted(set(values))
    return found


def _annotation_choices(annotation: Any) -> list[str]:
    """Stringified choices declared by an Enum (including IntEnum) or Literal."""
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        found: list[str] = []
        for arg in get_args(annotation):
            if arg is not type(None):
                found.extend(_annotation_choices(arg))
        return list(dict.fromkeys(found))
    if origin is Literal:
        return [
            str(v)
            for v in get_args(annotation)
            if isinstance(v, (str, int)) and not isinstance(v, bool)
        ]
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return [
            str(member.value)
            for member in annotation
            if isinstance(member.value, (str, int))
            and not isinstance(member.value, bool)
        ]
    return []


def _model_choices(
    view: Any, document: Mapping[str, Any]
) -> dict[str, list[str]]:
    """Dropdown choices declared directly on a model's annotations (IntEnum, Literal)."""
    if view is None:
        return {}
    model = view.model_of(document)
    found: dict[str, list[str]] = {}
    for key, info in model.model_fields.items():
        choices = _annotation_choices(info.annotation)
        if choices:
            found[stored_key(key, info.alias)] = choices
    return found


def named_values(
    row: FieldForm, options: Mapping[str, list[str]]
) -> list[str]:
    """The values a field may take when the model names them (one or
    more); the value it holds now is among them, so it can be kept."""
    choices = options.get(row.name, [])
    if row.widget != "text" or not choices:
        return []
    if row.value and row.value not in choices:
        return [*choices, row.value]
    return choices


def _inputmode(value: Any, declared: Declared | None) -> str:
    """HTML inputmode hint for numeric/decimal inline inputs."""
    kind = _kind_of(value) or (declared.kind if declared else None)
    if kind in ("int", "long"):
        return "numeric"
    if kind in ("double", "decimal"):
        return "decimal"
    return ""


def _lookup_target(
    value: Any, declared: Declared | None, known: Collection[str]
) -> str:
    """Target collection name for a Link[T] / DBRef field when known in panel."""
    target = (
        declared.target
        if declared is not None and declared.target
        else (value.collection if isinstance(value, DBRef) else None)
    )
    if target and target in known:
        return target
    return ""


def _inline_entry(
    row: FieldForm,
    raw_value: Any,
    meta: Declared | None,
    choices: list[str],
    ids: IdTypes,
    lookup_url: Callable[[str], str] | None,
    *,
    unset: bool = False,
) -> dict[str, str]:
    target = _lookup_target(raw_value, meta, ids)
    lookup = (
        (
            lookup_url(target)
            if lookup_url is not None
            else f"/c/{quote(target, safe='')}/lookup"
        )
        if target
        else ""
    )
    return {
        "old": row.value,
        "widget": row.widget,
        "nullable": "1" if row.nullable else "",
        "null": "1" if row.null else "",
        "unset": "1" if unset else "",
        "options": json.dumps(choices) if choices else "",
        "inputmode": "" if choices else _inputmode(raw_value, meta),
        "lookup": lookup,
    }


def inline_fields(
    document: Mapping[str, Any],
    view: Any,
    ids: IdTypes,
    options: Mapping[str, list[str]] | None = None,
    lookup_url: Callable[[str], str] | None = None,
) -> dict[str, dict[str, str]]:
    """
    The fields of a document that can be changed in place, by name: top-level
    fields and nested dot-paths inside editable objects and lists, each with
    its current text, widget, nullability, inputmode, lookup URL, and choices.
    A model can lock or leave out fields; a locked or sensitive field has none.
    """
    locked, omit = (
        view.locked_and_omitted([*document, *view.declared])
        if view is not None
        else (frozenset(), frozenset())
    )
    declared = declared_fields(view, document, ids)
    named = {**_model_choices(view, document), **(options or {})}
    found: dict[str, dict[str, str]] = {}
    budget = [MAX_OUTLINE_NODES]

    def walk_nested(container: Any, prefix: str, level: int) -> None:
        if level <= 0 or budget[0] <= 0:
            return
        pairs = (
            container.items()
            if isinstance(container, Mapping)
            else enumerate(container)
        )
        for index, (key, child_val) in enumerate(pairs):
            if index >= MAX_OUTLINE_ITEMS or budget[0] <= 0:
                break
            part = str(key)
            if not part or "." in part or part.startswith("$"):
                continue
            budget[0] -= 1
            path = f"{prefix}.{part}"
            meta, raw_choices, sensitive = declared_at_path(
                view, document, path, ids
            )
            if sensitive:
                continue
            child_row = _field_form(path, child_val, meta)
            if child_row.widget == "locked":
                continue
            choices = named_values(child_row, {path: raw_choices})
            found[path] = _inline_entry(
                child_row, child_val, meta, choices, ids, lookup_url
            )
            if isinstance(child_val, Mapping | list | tuple) and child_val:
                walk_nested(child_val, path, level - 1)

    for row in fields_for_edit(document, locked, omit, declared):
        if row.widget == "locked":
            continue
        choices = named_values(row, named)
        meta = declared.get(row.name)
        raw_value = document.get(row.name)
        found[row.name] = _inline_entry(
            row,
            raw_value,
            meta,
            choices,
            ids,
            lookup_url,
            unset=row.name not in document,
        )
        if (
            row.name in document
            and isinstance(raw_value, Mapping | list | tuple)
            and raw_value
        ):
            walk_nested(raw_value, row.name, MAX_OUTLINE_DEPTH - 1)
    return found


def arranged(
    rows: list[dict[str, Any]],
    fieldsets: Sequence[tuple[str | None, Sequence[str]]],
) -> list[dict[str, Any]]:
    """
    The rows of a document page in the order of the model's fieldsets, the
    first row of each set carrying its heading. A field of no set follows
    under "Other"; a field named in two sets stays in the first. A row is a
    top level field (depth 0) with the rows inside it after it.
    """
    if not fieldsets:
        return rows
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row["depth"] == 0:
            groups[row["key"]] = [row]
        else:
            groups[next(reversed(groups))].append(row)
    out: list[dict[str, Any]] = []
    for heading, names in fieldsets:
        first = True
        for name in names:
            group = groups.pop(name, None)
            if group is None:
                continue
            out += [{**group[0], "heading": heading if first else None}]
            out += group[1:]
            first = False
    rest = [row for group in groups.values() for row in group]
    if rest:
        rest[0] = {**rest[0], "heading": "Other"}
    return [*out, *rest]


@dataclass(frozen=True, slots=True)
class CreateField:
    """One field of a schema-driven create or duplicate drawer."""

    name: str
    kind: str | None
    type_label: str
    widget: str  # text, number, bool, select, datetime, json
    value: str = ""
    placeholder: str = ""
    required: bool = False
    nullable: bool = False
    options: tuple[str, ...] = ()
    note: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class CreateFieldGroup:
    """A fieldset (or ungrouped block) of fields in the create drawer."""

    heading: str | None
    fields: tuple[CreateField, ...]


@dataclass(frozen=True, slots=True)
class CreateParseResult:
    """Parsed document and any per-field parse errors from the create form."""

    document: dict[str, Any]
    field_errors: dict[str, str]


def _create_widget(kind: str | None, choices: tuple[str, ...]) -> str:
    if choices:
        return "select"
    if kind == "bool":
        return "bool"
    if kind in ("int", "long", "double", "decimal"):
        return "number"
    if kind == "date":
        return "datetime"
    if kind is None:
        return "json"
    return "text"


def _create_text(value: Any, widget: str) -> str:
    if value is None:
        return ""
    if isinstance(value, enum.Enum):
        return str(value.value)
    if widget == "datetime" and isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S")
    return field_text(value)


def _declared_for_create(view: Any, ids: IdTypes) -> dict[str, Declared]:
    declared = declared_fields(view, {}, ids)
    id_types_seq = view.schema.id_type
    if len(id_types_seq) == 1 and isinstance(id_types_seq[0], Scalar):
        only = id_types_seq[0]
        named = str(only.bson_type)
        if named == "binData" and only.subtype == 4:
            named = "uuid"
        declared["_id"] = Declared(named, False)
    return declared


def fields_for_create(
    view: Any,
    ids: IdTypes,
    *,
    values: Mapping[str, Any] | None = None,
    raw_form: Mapping[str, str] | None = None,
    field_errors: Mapping[str, str] | None = None,
    include_hidden: bool = False,
) -> list[CreateFieldGroup]:
    """Build typed create-form fields grouped by `ModelAdmin.fieldsets`."""
    declared = _declared_for_create(view, ids)
    choices_map = {
        **enum_options(view.schema.root),
        **_model_choices(view, {}),
    }
    by_name: dict[str, CreateField] = {}
    for key, info in view.model.model_fields.items():
        name = stored_key(key, info.alias)
        if name not in view.declared or name == view.class_key:
            continue
        required = info.is_required()
        if name == "_id" and not required:
            continue
        if (
            not include_hidden
            and name != "_id"
            and (
                name in view.exclude
                or (bool(view.admin.fields) and not view.shown(name))
            )
        ):
            continue
        meta = declared.get(name)
        kind = meta.kind if meta is not None else None
        nullable = meta.nullable if meta is not None else False
        choices = tuple(choices_map.get(name, ()))
        widget = _create_widget(kind, choices)
        if raw_form is not None and f"f_{name}" in raw_form:
            value = raw_form[f"f_{name}"]
        elif values is not None and name in values:
            value = _create_text(values[name], widget)
        elif info.default is not PydanticUndefined:
            value = _create_text(info.default, widget)
        else:
            value = ""
        by_name[name] = CreateField(
            name=name,
            kind=kind,
            type_label=kind or "json",
            widget=widget,
            value=value,
            required=required,
            nullable=nullable,
            options=choices,
            note="Optional (leave blank for null)" if nullable else "",
            error=(field_errors or {}).get(name, ""),
        )
    if not view.fieldsets:
        return [CreateFieldGroup(None, tuple(by_name.values()))]
    groups: list[CreateFieldGroup] = []
    for heading, names in view.fieldsets:
        picked = [by_name.pop(n) for n in names if n in by_name]
        if picked:
            groups.append(CreateFieldGroup(heading, tuple(picked)))
    if by_name:
        groups.append(CreateFieldGroup("Other", tuple(by_name.values())))
    return groups


def parse_create_form(
    view: Any,
    ids: IdTypes,
    form: Mapping[str, str],
    *,
    include_hidden: bool = False,
) -> CreateParseResult:
    """Parse submitted `f_<field>` values into a document dict and field errors."""
    declared = _declared_for_create(view, ids)
    groups = fields_for_create(view, ids, include_hidden=include_hidden)
    document: dict[str, Any] = {}
    field_errors: dict[str, str] = {}
    for group in groups:
        for item in group.fields:
            raw = form.get(f"f_{item.name}")
            if raw is None:
                continue
            cleaned = lines(raw)
            if cleaned == "":
                if item.nullable:
                    document[item.name] = None
                elif item.widget == "text" and item.kind == "string":
                    document[item.name] = ""
                continue
            try:
                document[item.name] = _parse_like(
                    None, cleaned, declared.get(item.name)
                )
            except (
                ValueError,
                ArithmeticError,
                InvalidId,
                TypeError,
                AccessError,
                FormError,
                FilterError,
            ) as error:
                message, _ = _reason_parts(
                    error, None, declared.get(item.name)
                )
                full = (
                    with_hint(error)
                    if isinstance(error, FormError | AccessError | FilterError)
                    else message
                )
                field_errors[item.name] = full
    return CreateParseResult(document=document, field_errors=field_errors)


def split_model_problems(
    problems: Sequence[str], field_names: Collection[str]
) -> tuple[dict[str, str], list[str]]:
    """Split model validation lines into inline field errors and top-level notices."""
    field_errors: dict[str, str] = {}
    top_problems: list[str] = []
    for text in problems:
        place, sep, message = text.partition(": ")
        top = place.split(".", 1)[0]
        if sep and place != "the document" and top in field_names:
            field_errors.setdefault(top, message)
        else:
            top_problems.append(text)
    return field_errors, top_problems
