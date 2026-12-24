"""
Reading and writing the IR as JSON.

`dumps` is deterministic (sorted keys, stable ordering from the IR itself),
so a saved schema diffs cleanly in git. `loads` validates the shape and the
version and reports problems as `IRError` with the path of the bad value.
Unknown extra keys are ignored so older code can read newer files that only
added optional information.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, cast

from beanie._json import loads_bounded
from beanie._optional import pip_command
from beanie.exceptions import IRError, IRVersionError, SampleOptionsError
from beanie.platform.introspection._ir import (
    IR_VERSION,
    AnyType,
    ArrayType,
    CollectionSchema,
    Constraints,
    DatabaseSchema,
    DiscriminatorHint,
    DynamicKeys,
    EnumType,
    FieldSchema,
    Hints,
    IndexSpec,
    JsonScalar,
    ObjectType,
    SampleStats,
    Scalar,
    SearchIndexSpec,
    ServerInfo,
    TypeRef,
    parse_kind,
    parse_source,
)
from beanie.platform.introspection._sampler import parse_strategy

# Upgrades from IR version N to N + 1. Empty until the IR changes.
_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}
_MAX_DEPTH = 128
_REWRITE_HINT = (
    "The schema file is damaged or was written by hand: "
    "write it again with `beanie inspect --out schema.json`."
)

# ---------------------------------------------------------------- writing


def _type_to_dict(node: TypeRef) -> dict[str, Any]:
    if isinstance(node, Scalar):
        return {
            "kind": "scalar",
            "bson_type": node.bson_type,
            "subtype": node.subtype,
        }
    if isinstance(node, AnyType):
        return {"kind": "any"}
    if isinstance(node, EnumType):
        return {"kind": "enum", "values": list(node.values)}
    if isinstance(node, ArrayType):
        return {
            "kind": "array",
            "items": [_type_to_dict(t) for t in node.items],
        }
    return {
        "kind": "object",
        "fields": [_field_to_dict(f) for f in node.fields],
        "dynamic_keys": _dynamic_to_dict(node.dynamic_keys),
    }


def _dynamic_to_dict(value: DynamicKeys | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "key_pattern": value.key_pattern,
        "value_types": [_type_to_dict(t) for t in value.value_types],
    }


def _field_to_dict(field: FieldSchema) -> dict[str, Any]:
    c, h = field.constraints, field.hints
    return {
        "name": field.name,
        "types": [_type_to_dict(t) for t in field.types],
        "presence": field.presence,
        "required": field.required,
        "nullable": field.nullable,
        "source": field.source,
        "constraints": {
            "minimum": c.minimum,
            "maximum": c.maximum,
            "min_length": c.min_length,
            "max_length": c.max_length,
            "pattern": c.pattern,
            "enum": None if c.enum is None else list(c.enum),
            "raw": c.raw,
        },
        "hints": {
            "enum_values": None
            if h.enum_values is None
            else list(h.enum_values),
            "ref_collection": h.ref_collection,
            "format": h.format,
            "sensitive": h.sensitive,
            "classes": None if h.classes is None else list(h.classes),
        },
    }


def _collection_to_dict(col: CollectionSchema) -> dict[str, Any]:
    return {
        "name": col.name,
        "kind": col.kind,
        "source": col.source,
        "id_type": [_type_to_dict(t) for t in col.id_type],
        "root": _type_to_dict(col.root),
        "indexes": [
            {
                "name": i.name,
                "keys": [[key, direction] for key, direction in i.keys],
                "unique": i.unique,
                "sparse": i.sparse,
                "expire_after_seconds": i.expire_after_seconds,
                "partial_filter": i.partial_filter,
                "collation": i.collation,
                "options": i.options,
            }
            for i in col.indexes
        ],
        "search_indexes": [
            {"name": s.name, "type": s.type, "definition": s.definition}
            for s in col.search_indexes
        ],
        "validator": col.validator,
        "options": col.options,
        "stats": None
        if col.stats is None
        else {
            "sampled": col.stats.sampled,
            "estimated_total": col.stats.estimated_total,
            "strategy": col.stats.strategy,
            "seed": col.stats.seed,
        },
        "discriminator": None
        if col.discriminator is None
        else {
            "field": col.discriminator.field,
            "values": list(col.discriminator.values),
        },
        "view_of": col.view_of,
        "notes": list(col.notes),
        "error": col.error,
    }


def to_dict(schema: DatabaseSchema) -> dict[str, Any]:
    """JSON-safe dictionary form of a schema."""
    return {
        "ir_version": schema.ir_version,
        "database": schema.database,
        "generated_at": schema.generated_at,
        "server": {
            "version": schema.server.version,
            "is_atlas": schema.server.is_atlas,
            "topology": schema.server.topology,
        },
        "collections": [_collection_to_dict(c) for c in schema.collections],
    }


def dumps(schema: DatabaseSchema, *, indent: int | None = 2) -> str:
    """Deterministic JSON text, ending with a newline."""
    return json.dumps(to_dict(schema), indent=indent, sort_keys=True) + "\n"


# ---------------------------------------------------------------- reading


def _mapping(value: object, path: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise IRError(
            f"{path}: expected an object, got {type(value).__name__}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return cast("Mapping[str, Any]", value)


def _list(data: Mapping[str, Any], key: str, path: str) -> list[Any]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise IRError(
            f"{path}.{key}: expected a list, got {type(value).__name__}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _require(data: Mapping[str, Any], key: str, path: str) -> Any:
    if key not in data:
        raise IRError(
            f"{path}: missing required key {key!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return data[key]


def _str(data: Mapping[str, Any], key: str, path: str) -> str:
    value = _require(data, key, path)
    if not isinstance(value, str):
        raise IRError(
            f"{path}.{key}: expected a string, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _str_default(
    data: Mapping[str, Any], key: str, path: str, default: str
) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise IRError(
            f"{path}.{key}: expected a string, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _opt_str(data: Mapping[str, Any], key: str, path: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise IRError(
            f"{path}.{key}: expected a string or null, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _bool(data: Mapping[str, Any], key: str, path: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise IRError(
            f"{path}.{key}: expected a boolean, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _opt_int(data: Mapping[str, Any], key: str, path: str) -> int | None:
    value = data.get(key)
    if value is not None and not _is_int(value):
        raise IRError(
            f"{path}.{key}: expected an integer or null, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _req_int(data: Mapping[str, Any], key: str, path: str) -> int:
    value = _opt_int(data, key, path)
    if value is None:
        raise IRError(
            f"{path}: missing required key {key!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _opt_number(
    data: Mapping[str, Any], key: str, path: str
) -> int | float | None:
    value = data.get(key)
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int | float)
    ):
        raise IRError(
            f"{path}.{key}: expected a number or null, got {value!r}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    return value


def _str_tuple(
    data: Mapping[str, Any], key: str, path: str
) -> tuple[str, ...]:
    items = _list(data, key, path)
    for item in items:
        if not isinstance(item, str):
            raise IRError(
                f"{path}.{key}: expected strings, got {item!r}",
                hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
            )
    return tuple(items)


def _opt_str_tuple(
    data: Mapping[str, Any], key: str, path: str
) -> tuple[str, ...] | None:
    if data.get(key) is None:
        return None
    return _str_tuple(data, key, path)


def _type_from_dict(value: object, path: str, *, depth: int = 0) -> TypeRef:
    if depth > _MAX_DEPTH:
        raise IRError(
            f"{path}: IR nesting is too deep (exceeds {_MAX_DEPTH} levels)",
            hint=_REWRITE_HINT,
        )
    data = _mapping(value, path)
    kind = data.get("kind")
    if kind == "scalar":
        return Scalar(
            _str(data, "bson_type", path), _opt_int(data, "subtype", path)
        )
    if kind == "any":
        return AnyType()
    if kind == "enum":
        return EnumType(_str_tuple(data, "values", path))
    if kind == "array":
        return ArrayType(_types(data, "items", path, depth=depth + 1))
    if kind == "object":
        fields = tuple(
            _field_from_dict(f, f"{path}.fields[{n}]", depth=depth + 1)
            for n, f in enumerate(_list(data, "fields", path))
        )
        raw_dynamic = data.get("dynamic_keys")
        dynamic = None
        if raw_dynamic is not None:
            dyn = _mapping(raw_dynamic, f"{path}.dynamic_keys")
            dynamic = DynamicKeys(
                _opt_str(dyn, "key_pattern", f"{path}.dynamic_keys"),
                _types(
                    dyn,
                    "value_types",
                    f"{path}.dynamic_keys",
                    depth=depth + 1,
                ),
            )
        return ObjectType(fields, dynamic)
    raise IRError(
        f"{path}: unknown type kind {kind!r}",
        hint=_REWRITE_HINT,
    )


def _types(
    data: Mapping[str, Any], key: str, path: str, *, depth: int = 0
) -> tuple[TypeRef, ...]:
    return tuple(
        _type_from_dict(t, f"{path}.{key}[{n}]", depth=depth)
        for n, t in enumerate(_list(data, key, path))
    )


def _json_scalars(
    data: Mapping[str, Any], key: str, path: str
) -> tuple[JsonScalar, ...] | None:
    if data.get(key) is None:
        return None
    items = _list(data, key, path)
    for item in items:
        if not (item is None or isinstance(item, str | int | float | bool)):
            raise IRError(
                f"{path}.{key}: expected scalar values, got {item!r}",
                hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
            )
    return tuple(items)


def _field_from_dict(
    value: object, path: str, *, depth: int = 0
) -> FieldSchema:
    data = _mapping(value, path)
    c = _mapping(data.get("constraints", {}), f"{path}.constraints")
    h = _mapping(data.get("hints", {}), f"{path}.hints")
    presence = data.get("presence", 1.0)
    if isinstance(presence, bool) or not isinstance(presence, int | float):
        raise IRError(
            f"{path}.presence: expected a number, got {presence!r}",
            hint=_REWRITE_HINT,
        )
    name = _str(data, "name", path)
    types = _types(data, "types", path, depth=depth)
    required = _bool(data, "required", path, False)
    nullable = _bool(data, "nullable", path, False)
    raw_source = _str_default(data, "source", path, "inferred")
    constraints = Constraints(
        minimum=_opt_number(c, "minimum", f"{path}.constraints"),
        maximum=_opt_number(c, "maximum", f"{path}.constraints"),
        min_length=_opt_int(c, "min_length", f"{path}.constraints"),
        max_length=_opt_int(c, "max_length", f"{path}.constraints"),
        pattern=_opt_str(c, "pattern", f"{path}.constraints"),
        enum=_json_scalars(c, "enum", f"{path}.constraints"),
        raw=_opt_str(c, "raw", f"{path}.constraints"),
    )
    hints = Hints(
        enum_values=_opt_str_tuple(h, "enum_values", f"{path}.hints"),
        ref_collection=_opt_str(h, "ref_collection", f"{path}.hints"),
        format=_opt_str(h, "format", f"{path}.hints"),
        sensitive=_bool(h, "sensitive", f"{path}.hints", False),
        classes=_opt_str_tuple(h, "classes", f"{path}.hints"),
    )
    try:
        return FieldSchema(
            name=name,
            types=types,
            presence=float(presence),
            required=required,
            nullable=nullable,
            source=parse_source(raw_source),
            constraints=constraints,
            hints=hints,
        )
    except ValueError as error:
        raise IRError(f"{path}: {error}", hint=_REWRITE_HINT) from error


def _index_from_dict(value: object, path: str) -> IndexSpec:
    data = _mapping(value, path)
    keys: list[tuple[str, str | int]] = []
    for n, pair in enumerate(_list(data, "keys", path)):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or not (isinstance(pair[1], str) or _is_int(pair[1]))
        ):
            raise IRError(
                f"{path}.keys[{n}]: expected [name, direction], got {pair!r}",
                hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
            )
        keys.append((pair[0], pair[1]))
    return IndexSpec(
        name=_str(data, "name", path),
        keys=tuple(keys),
        unique=_bool(data, "unique", path, False),
        sparse=_bool(data, "sparse", path, False),
        expire_after_seconds=_opt_int(data, "expire_after_seconds", path),
        partial_filter=_opt_str(data, "partial_filter", path),
        collation=_opt_str(data, "collation", path),
        options=_opt_str(data, "options", path),
    )


def _strategy(value: str, path: str) -> str:
    """The strategy of a stored sample is one of the known ones, with the place
    in the message like `kind` and `source`."""
    try:
        return parse_strategy(value)
    except SampleOptionsError as error:
        raise IRError(
            f"{path}.stats: {error}",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        ) from error


def _collection_from_dict(value: object, path: str) -> CollectionSchema:
    data = _mapping(value, path)
    root = _type_from_dict(_require(data, "root", path), f"{path}.root")
    if not isinstance(root, ObjectType):
        raise IRError(
            f"{path}.root: expected an object type",
            hint="The schema file is damaged or was written by hand: write it again with `beanie inspect --out schema.json`.",
        )
    stats = None
    if data.get("stats") is not None:
        s = _mapping(data["stats"], f"{path}.stats")
        stats = SampleStats(
            sampled=_req_int(s, "sampled", f"{path}.stats"),
            estimated_total=_opt_int(s, "estimated_total", f"{path}.stats"),
            strategy=_strategy(_str(s, "strategy", f"{path}.stats"), path),
            seed=_opt_int(s, "seed", f"{path}.stats"),
        )
    discriminator = None
    if data.get("discriminator") is not None:
        d = _mapping(data["discriminator"], f"{path}.discriminator")
        discriminator = DiscriminatorHint(
            _str(d, "field", f"{path}.discriminator"),
            _str_tuple(d, "values", f"{path}.discriminator"),
        )
    search = []
    for n, raw in enumerate(_list(data, "search_indexes", path)):
        item = _mapping(raw, f"{path}.search_indexes[{n}]")
        where = f"{path}.search_indexes[{n}]"
        search.append(
            SearchIndexSpec(
                _str(item, "name", where),
                _str(item, "type", where),
                _str(item, "definition", where),
            )
        )
    name = _str(data, "name", path)
    raw_kind = _str(data, "kind", path)
    raw_source = _str(data, "source", path)
    id_type = _types(data, "id_type", path)
    indexes = tuple(
        _index_from_dict(i, f"{path}.indexes[{n}]")
        for n, i in enumerate(_list(data, "indexes", path))
    )
    validator = _opt_str(data, "validator", path)
    options = _opt_str(data, "options", path)
    view_of = _opt_str(data, "view_of", path)
    notes = _str_tuple(data, "notes", path)
    error_text = _opt_str(data, "error", path)
    try:
        return CollectionSchema(
            name=name,
            kind=parse_kind(raw_kind),
            source=parse_source(raw_source),
            id_type=id_type,
            root=root,
            indexes=indexes,
            search_indexes=tuple(search),
            validator=validator,
            options=options,
            stats=stats,
            discriminator=discriminator,
            view_of=view_of,
            notes=notes,
            error=error_text,
        )
    except ValueError as error:
        raise IRError(f"{path}: {error}", hint=_REWRITE_HINT) from error


def _from_dict(
    value: object,
    *,
    ir_version: int = IR_VERSION,
    migrations: Mapping[
        int, Callable[[dict[str, Any]], dict[str, Any]]
    ] = _MIGRATIONS,
) -> DatabaseSchema:
    data = dict(_mapping(value, "$"))
    version = data.get("ir_version")
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version < 1
    ):
        raise IRError(
            f"$.ir_version: expected a positive integer, got {version!r}",
            hint="Set ir_version to a positive integer, or write the file again with `beanie inspect --out schema.json`.",
        )
    if version > ir_version:
        raise IRVersionError(
            f"schema uses IR version {version}, which is newer than the "
            f"supported version {ir_version}; upgrade beanie to read it",
            hint=f"Upgrade beanie ({pip_command('beanie', upgrade=True)}) or write "
            "the schema again with the installed version.",
        )
    for step in range(version, ir_version):
        migrator = migrations.get(step)
        if migrator is None:
            raise IRVersionError(
                f"no migration defined from IR version {step} to {step + 1}",
                hint=_REWRITE_HINT,
            )
        data = migrator(data)
    server = _mapping(_require(data, "server", "$"), "$.server")
    database = _str(data, "database", "$")
    generated_at = _str(data, "generated_at", "$")
    server_info = ServerInfo(
        _str(server, "version", "$.server"),
        _bool(server, "is_atlas", "$.server", False),
        _str(server, "topology", "$.server"),
    )
    collections = tuple(
        _collection_from_dict(c, f"$.collections[{n}]")
        for n, c in enumerate(_list(data, "collections", "$"))
    )
    try:
        return DatabaseSchema(
            database=database,
            generated_at=generated_at,
            server=server_info,
            collections=collections,
        )
    except ValueError as error:
        raise IRError(f"$: {error}", hint=_REWRITE_HINT) from error


def from_dict(value: object) -> DatabaseSchema:
    """Build a schema from its dictionary form, validating as it goes."""
    return _from_dict(value)


def loads(text: str) -> DatabaseSchema:
    """Parse JSON text produced by `dumps`."""
    try:
        data = loads_bounded(text, max_depth=_MAX_DEPTH)
    except json.JSONDecodeError as error:
        raise IRError(
            f"invalid JSON: {error}",
            hint="The file is not valid JSON: check it for a cut-off or edited text, or write it again with `beanie inspect --out schema.json`.",
        ) from error
    except RecursionError as error:
        raise IRError(
            "JSON nesting is too deep to parse",
            hint=_REWRITE_HINT,
        ) from error
    return from_dict(data)
