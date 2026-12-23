"""Reading a stored row, and checking a row that is written: the two walks
over the places of a class that the database holds in its own types.

The READ. The database holds `Decimal128`, and the validation of a plain
`Decimal` refuses it, while a field typed `DecimalAnnotation` accepts it: the
Decimal128 values in the places where the class says `Decimal` are turned into
Decimals. Likewise it holds a compiled pattern as `bson.Regex`, which the
validation of a `re.Pattern` refuses: the `bson.Regex` values in the places
where the class says `re.Pattern` are compiled (a text pattern for `re.Pattern`
and `re.Pattern[str]`, a bytes pattern for `re.Pattern[bytes]`). A stored regex
that Python cannot compile is left as stored and fails the validation like
any stored value that does not fit.

The WRITE CHECK. A bytes pattern is stored as the same `bson.Regex` as a text
pattern, only without the UNICODE flag, so a bytes pattern in a place that the
class types as a text pattern (a plain `re.Pattern`) would read back as text. The check walks the row (or the value
of an update operator, put into a row by its path) with the same plans and
refuses that pattern with a `ModelError`. One table says what each kind of
place does: the read converts, the write check refuses.

The places are read from the core schema that Pydantic built for the class,
not from the Python types. Pydantic has already resolved there what a type
hides: aliases, forward references, recursion, unions, discriminated unions,
tuples, nested models, and the next kind of type that comes along is a node
of the same few kinds. A schema node this module does not know is left as it
is (that place reads as it did before). Nothing is changed on the class or in
the process; the function that does the work is built once, kept beside the
class, and dropped with the other plans of the class.

Not converted, because the value must reach its reader as stored: a place
typed `DecimalAnnotation` (it converts itself), a place behind a validator of
the user that runs first on that field or value, and a union with a member
that takes any value (`Any`, `object`, `Decimal128`, `bson.Regex`).
"""

import re
from collections.abc import Callable, Iterator
from typing import Any, cast

import bson
from pydantic import BaseModel, TypeAdapter

from beanie._odm import binding
from beanie._odm.fields.object_id import BeanieObjectId
from beanie._odm.fields.sensitive_value import SENSITIVE_WRAP
from beanie._odm.fields.stored_context import STORED_CONTEXT
from beanie._odm.utils.class_cache import ClassCache
from beanie._odm.utils.core_loader import load_core
from beanie.exceptions import ModelError


def _pattern_checks() -> dict[Any, str]:
    """The check Pydantic puts in the schema of `re.Pattern`,
    `re.Pattern[str]` and `re.Pattern[bytes]`, read from the schema that
    Pydantic builds for each: "p" for a text pattern, "b" for a bytes one."""
    checks: dict[Any, str] = {}
    for annotation, kind in (
        (re.Pattern, "p"),
        (re.Pattern[str], "p"),
        (re.Pattern[bytes], "b"),
    ):
        schema: Any = TypeAdapter(annotation).core_schema
        checks[schema["function"]["function"]] = kind
    return checks


_PATTERN_CHECKS = _pattern_checks()
_PASS = frozenset(
    {"nullable", "default", "function-after", "custom-error", "model"}
)
_SEQUENCES = frozenset({"list", "set", "frozenset", "generator"})
_BEFORE = frozenset({"function-before", "function-wrap"})
# What a validator of the user can stand in front of and still be a validator
# of the whole row (a model, a dataclass) and not of one value.
_ROWS = frozenset(
    {
        "model",
        "model-fields",
        "typed-dict",
        "dataclass",
        "dataclass-args",
        "definition-ref",
        "definitions",
    }
)

# None, "d" (a plain Decimal), "D" (a DecimalAnnotation that converts itself),
# "o" (a BeanieObjectId), "p" (a text pattern), "b" (a bytes pattern),
# ("l", p), ("v", p), ("t", [p]), ("m", {key: p}),
# ("e", {key: p}, p, {every declared key}) (a row with a plan for the keys
# that nobody declared, its extras), ("u", [p]),
# ("g", key, {tag: p}), ("a", [p], {name: p}) or ("r", name)
_Plan = Any
_Convert = Callable[[Any], Any]

# Names of model validators that Beanie itself puts on every Document and that
# only touch back links, so they are safe with natively decoded values.
_OWN_VALIDATORS = frozenset({"_fill_back_refs_validator"})
_OWN_MODULE = "beanie.documents"


def _is_ours(node: dict[str, Any]) -> bool:
    function = node.get("function")
    return (
        isinstance(function, dict)
        and function.get("function") is load_core().decimal128_to_decimal
    )


def _is_object_id(node: dict[str, Any]) -> bool:
    function = node.get("function")
    return (
        isinstance(function, dict)
        and function.get("function") == BeanieObjectId._from_python
    )


def _is_own_model_validator(node: dict[str, Any]) -> bool:
    fn = node["function"]["function"]
    fn = getattr(fn, "__func__", fn)
    return (
        getattr(fn, "__name__", None) in _OWN_VALIDATORS
        and getattr(fn, "__module__", None) == _OWN_MODULE
    )


def _pattern_kind(node: dict[str, Any]) -> str | None:
    function = node.get("function")
    if not isinstance(function, dict):
        return None
    return _PATTERN_CHECKS.get(function.get("function"))


def _is_sensitive(node: dict[str, Any]) -> bool:
    metadata = node.get("metadata")
    return isinstance(metadata, dict) and bool(metadata.get(SENSITIVE_WRAP))


def _peel(node: Any) -> Any:
    """The node under the wrappers that do not change what it reads from."""
    while isinstance(node, dict) and node.get("type") in (_PASS | _BEFORE):
        if node.get("type") == "model":
            return node
        node = node.get("schema")
    return node


def _kind_of(node: Any) -> Any:
    node = _peel(node)
    return node.get("type") if isinstance(node, dict) else None


def _takes_anything(node: Any) -> bool:
    node = _peel(node)
    kind = node.get("type") if isinstance(node, dict) else None
    return kind == "any" or (
        kind == "is-instance"
        and node.get("cls") in (bson.Decimal128, bson.Regex, object)
    )


class _Builder:
    def __init__(self, *, allow_model_before: bool = True) -> None:
        self.allow_model_before = allow_model_before
        self.definitions: dict[str, Any] = {}
        self.plans: dict[str, _Plan] = {}
        self.started: set[str] = set()

    def of_ref(self, ref: str) -> _Plan:
        # A definition is built once; a recursive reference points back at
        # the plan that is being built.
        if ref not in self.started:
            self.started.add(ref)
            schema = self.definitions.get(ref)
            self.plans[ref] = None if schema is None else self.build(schema)
        return ("r", ref)

    def build(self, node: Any) -> _Plan:
        kind = node.get("type") if isinstance(node, dict) else None
        if kind == "decimal":
            return "d"
        if kind == "function-plain":
            pattern = _pattern_kind(node)
            if pattern is not None:
                return pattern
            if _is_object_id(node):
                return "o"
            return None
        if kind in _PASS:
            return self.build(node.get("schema"))
        if kind == "function-before" and _is_ours(node):
            return "D"
        if kind == "function-wrap" and _is_sensitive(node):
            # the wrapper of `Sensitive[T]` only hands the value on to the
            # check of the type inside
            return self.build(node.get("schema"))
        if kind in _BEFORE:
            # A validator of the user that runs first sees the stored value.
            # One of a model sees the row: the Decimal and pattern places in it
            # are converted anyway (they could not be read otherwise). When
            # building a native decoder plan (`allow_model_before=False`), only
            # Beanie's own back-ref validator is safe; any user before/wrap
            # model validator switches the native plan off.
            inner = node.get("schema")
            if _kind_of(inner) in _ROWS and (
                self.allow_model_before or _is_own_model_validator(node)
            ):
                return self.build(inner)
            return None
        if kind == "definitions":
            for definition in node.get("definitions", []):
                self.definitions[definition["ref"]] = definition
            return self.build(node.get("schema"))
        if kind == "definition-ref":
            return self.of_ref(node["schema_ref"])
        if kind in _SEQUENCES:
            return self.wrap("l", self.build(node.get("items_schema")))
        if kind == "dict":
            return self.wrap("v", self.build(node.get("values_schema")))
        if kind == "tuple":
            return self.tuple(node)
        if kind in ("model-fields", "typed-dict", "dataclass-args"):
            return self.fields(node)
        if kind in ("dataclass", "call"):
            return self.build(
                node.get("schema") or node.get("arguments_schema")
            )
        if kind == "arguments":
            return self.arguments(node)
        if kind == "named-tuple":
            # current Pydantic: the fields of a named tuple are read like the
            # arguments of a call (older ones give a "call" with "arguments")
            return self.arguments({"arguments_schema": node.get("fields")})
        if kind == "union":
            return self.union(node)
        if kind == "tagged-union":
            return self.tagged(node)
        if kind == "lax-or-strict":
            return self.build(node.get("lax_schema"))
        if kind == "json-or-python":
            return self.build(node.get("python_schema"))
        if kind == "chain":
            steps = node.get("steps") or [None]
            return self.build(steps[0])
        return None

    @staticmethod
    def wrap(kind: str, inner: _Plan) -> _Plan:
        return None if inner is None else (kind, inner)

    def tuple(self, node: dict[str, Any]) -> _Plan:
        items = node.get("items_schema") or []
        if node.get("variadic_item_index") is None:
            plans = [self.build(item) for item in items]
            return ("t", plans) if any(p is not None for p in plans) else None
        if len(items) == 1:
            return self.wrap("l", self.build(items[0]))
        return None

    def arguments(self, node: dict[str, Any]) -> _Plan:
        """The arguments of a call (a named tuple): read from a sequence by
        position or from a dictionary by name."""
        positions: list[_Plan] = []
        names: dict[str, _Plan] = {}
        for argument in node.get("arguments_schema") or []:
            plan = self.build(argument.get("schema"))
            positions.append(plan)
            if plan is not None:
                names[argument.get("name")] = plan
        return ("a", positions, names) if names else None

    def fields(self, node: dict[str, Any]) -> _Plan:
        raw = node.get("fields") or {}
        if isinstance(raw, list):
            raw = {field.get("name"): field for field in raw}
        keys: dict[str, _Plan] = {}
        paths: list[tuple[tuple[Any, ...], _Plan]] = []
        for name, field in raw.items():
            plan = self.build(field.get("schema"))
            if plan is None:
                continue
            read_keys = list(_read_keys(field))
            stored_alias = field.get("serialization_alias")
            if (
                not self.allow_model_before
                and isinstance(stored_alias, str)
                and stored_alias in read_keys
            ):
                keys[stored_alias] = plan
                continue
            keys[name] = plan
            for alias in read_keys:
                keys[alias] = plan
            paths.extend((path, plan) for path in _read_paths(field))
        extras = self.build(node.get("extras_schema"))
        base: _Plan = ("m", keys) if keys else None
        if extras is not None:
            declared = set(raw)
            for field in raw.values():
                declared.update(_read_keys(field))
            base = ("e", keys, extras, frozenset(declared))
        # a value read from a path of many steps is converted where the path
        # finds it; the steps are no keys of the row, so they stay out of
        # `keys` and `declared`
        return ("x", base, paths) if paths else base

    def union(self, node: dict[str, Any]) -> _Plan:
        """A stored Decimal128 can only be taken by a Decimal member and a
        stored regex by a pattern member, so each is converted for the
        union. Left as stored: a union with a member that takes any value,
        which keeps taking the stored value as it did."""
        members = [
            choice[0] if isinstance(choice, tuple) else choice
            for choice in node.get("choices", [])
        ]
        if any(_takes_anything(member) for member in members):
            return None
        plans = [self.build(member) for member in members]
        plans = [plan for plan in plans if plan is not None]
        return ("u", plans) if plans else None

    def tagged(self, node: dict[str, Any]) -> _Plan:
        choices: dict[Any, _Plan] = {}
        for tag, member in (node.get("choices") or {}).items():
            plan = self.build(member)
            if plan is not None:
                choices[tag] = plan
        if not choices:
            return None
        paths = _discriminator_paths(node.get("discriminator"))
        if paths is None:
            raise ModelError(
                "a tagged union that has a Decimal or pattern member has a "
                f"discriminator Beanie cannot read ({node.get('discriminator')!r})",
                hint="Use a field name as the discriminator: Field(discriminator='kind'); a function discriminator cannot be used with a Decimal or pattern member.",
            )
        return ("g", paths, choices)


def _discriminator_paths(raw: Any) -> tuple[tuple[str, ...], ...] | None:
    """The places the tag of a tagged union can be stored at: the name of
    the field, or a list of paths (the name and the alias of the field give
    two). None when the discriminator is not made of names."""
    if isinstance(raw, str):
        return ((raw,),)
    if not isinstance(raw, list) or not raw:
        return None
    paths: list[tuple[str, ...]] = []
    for item in raw:
        if isinstance(item, str):
            item = [item]
        if not isinstance(item, list) or not item:
            return None
        if not all(isinstance(step, str) for step in item):
            return None
        paths.append(tuple(item))
    return tuple(paths)


def _tag_at(value: dict[str, Any], paths: tuple[tuple[str, ...], ...]) -> Any:
    """The tag of `value`: the first path that is present."""
    for path in paths:
        found: Any = value
        for step in path:
            if not isinstance(found, dict) or step not in found:
                break
            found = found[step]
        else:
            return found
    return None


def _read_keys(field: dict[str, Any]) -> list[str]:
    """The top level keys a model field is read from, besides its name: a text
    `validation_alias` or `alias`, and each one-step choice of `AliasChoices`
    (the schema holds it as a list of paths, `[["id"], ["_id"]]`, the way the
    `id` of a document reads the stored `_id`). A bare `AliasPath` is a flat
    list of text steps, a path of many steps: it names no top level key."""
    alias = field.get("validation_alias")
    keys = [alias] if isinstance(alias, str) else []
    if isinstance(alias, list) and alias and isinstance(alias[0], list):
        keys += [
            path[0]
            for path in alias
            if len(path) == 1 and isinstance(path[0], str)
        ]
    if isinstance(field.get("alias"), str):
        keys.append(field["alias"])
    return keys


def _is_step(step: Any) -> bool:
    return isinstance(step, (str, int)) and not isinstance(step, bool)


def _read_paths(field: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The paths a model field is read from that are not a one-step choice
    (those are keys of the row, see `_read_keys`): a bare `AliasPath` of any
    length (the schema holds it as a flat list of steps, a step is a key or
    a list position) and each path of many steps among the choices of
    `AliasChoices` (a list of paths)."""
    alias = field.get("validation_alias")
    if not isinstance(alias, list) or not alias:
        return []
    if isinstance(alias[0], list):
        paths = [path for path in alias if len(path) > 1]
    else:
        paths = [alias]
    return [tuple(path) for path in paths if all(map(_is_step, path))]


def _convert_at(value: Any, path: tuple[Any, ...], convert: _Convert) -> Any:
    """`value` with `convert` applied to what `path` finds in it (a copy of
    the containers on the way when something changed, else `value` itself)."""
    step = path[0]
    if isinstance(value, dict):
        if step not in value:
            return value
    elif not (
        isinstance(value, list)
        and isinstance(step, int)
        and -len(value) <= step < len(value)
    ):
        return value
    found = value[step]
    new = (
        convert(found)
        if len(path) == 1
        else _convert_at(found, path[1:], convert)
    )
    if new is found:
        return value
    if isinstance(value, dict):
        return {**value, step: new}
    changed = list(value)
    changed[step] = new
    return changed


def _same(items: list[Any], value: Any) -> bool:
    return all(a is b for a, b in zip(items, value, strict=True))


def _rebuilt(items: list[Any], value: Any) -> Any:
    return items if isinstance(value, list) else type(value)(items)


def _identity(value: Any) -> Any:
    return value


def _leaf() -> _Convert:
    to_decimal = load_core().decimal128_to_decimal
    stored = bson.Decimal128

    def decimal(value: Any) -> Any:
        return to_decimal(value) if type(value) is stored else value

    return decimal


def _pattern(of_bytes: bool) -> _Convert:
    stored = bson.Regex

    def pattern(value: Any) -> Any:
        if type(value) is not stored:
            return value
        text, flags = value.pattern, value.flags
        if of_bytes:
            # the database holds the text of the pattern (UTF-8); a bytes
            # pattern has no UNICODE flag
            text, flags = text.encode(), flags & ~re.UNICODE
        try:
            return re.compile(text, flags)
        except (re.error, RecursionError, OverflowError, ValueError):
            return value

    return pattern


def _read_leaves() -> dict[str, _Convert]:
    """What the read does in each kind of place."""
    return {"d": _leaf(), "p": _pattern(False), "b": _pattern(True)}


class _Compiler:
    """Turns a plan into functions, once. A function returns its argument
    itself when nothing in it needs to change (a container is copied only
    when something in it changed: the value may be shared, the cache holds
    it)."""

    def __init__(
        self,
        plans: dict[str, _Plan],
        leaves: dict[str, _Convert] | None = None,
    ) -> None:
        # what is done in each kind of place: the read converts (the default),
        # the write check refuses
        self.leaves = leaves or _read_leaves()
        self.table: dict[str, _Convert] = {}
        for ref, plan in plans.items():
            self.table[ref] = self.compile(plan)

    def compile(self, plan: _Plan) -> _Convert:
        if plan is None:
            return _identity
        if isinstance(plan, str):
            return self.leaves.get(plan, _identity)
        build = {
            "r": self._r,
            "u": self._u,
            "l": self._l,
            "t": self._t,
            "a": self._a,
            "v": self._v,
            "m": self._m,
            "e": self._e,
            "g": self._g,
            "x": self._x,
        }[plan[0]]
        return build(plan)

    def _r(self, plan: _Plan) -> _Convert:
        table, ref = self.table, plan[1]

        def reference(value: Any) -> Any:
            return table[ref](value)

        return reference

    def _u(self, plan: _Plan) -> _Convert:
        members = [self.compile(member) for member in plan[1]]

        def union(value: Any) -> Any:
            for member in members:
                value = member(value)
            return value

        return union

    def _l(self, plan: _Plan) -> _Convert:
        inner = self.compile(plan[1])

        def sequence(value: Any) -> Any:
            if not isinstance(value, (list, tuple, set, frozenset)):
                return value
            items = [inner(item) for item in value]
            return value if _same(items, value) else _rebuilt(items, value)

        return sequence

    def _t(self, plan: _Plan) -> _Convert:
        members = [self.compile(member) for member in plan[1]]

        def fixed(value: Any) -> Any:
            if not isinstance(value, (list, tuple)) or len(value) != len(
                members
            ):
                return value
            items = [m(item) for m, item in zip(members, value, strict=True)]
            return value if _same(items, value) else _rebuilt(items, value)

        return fixed

    def _a(self, plan: _Plan) -> _Convert:
        members = [self.compile(member) for member in plan[1]]
        by_name = self._m(("m", plan[2]))

        def arguments(value: Any) -> Any:
            if isinstance(value, dict):
                return by_name(value)
            if not isinstance(value, (list, tuple)) or len(value) > len(
                members
            ):
                return value
            items = [m(item) for m, item in zip(members, value, strict=False)]
            return value if _same(items, value) else _rebuilt(items, value)

        return arguments

    def _v(self, plan: _Plan) -> _Convert:
        inner = self.compile(plan[1])

        def values(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            changed = {}
            for key, item in value.items():
                new = inner(item)
                if new is not item:
                    changed[key] = new
            return {**value, **changed} if changed else value

        return values

    def _m(self, plan: _Plan) -> _Convert:
        members = [(key, self.compile(sub)) for key, sub in plan[1].items()]

        def row(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            changed = {}
            for key, member in members:
                if key in value:
                    new = member(value[key])
                    if new is not value[key]:
                        changed[key] = new
            return {**value, **changed} if changed else value

        return row

    def _e(self, plan: _Plan) -> _Convert:
        """A row that also has a plan for the keys nobody declared."""
        declared_part = self._m(("m", plan[1]))
        extras = self.compile(plan[2])
        declared = plan[3]

        def row(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            value = declared_part(value)
            changed = {}
            for key, stored in value.items():
                if key not in declared:
                    new = extras(stored)
                    if new is not stored:
                        changed[key] = new
            return {**value, **changed} if changed else value

        return row

    def _x(self, plan: _Plan) -> _Convert:
        """A row whose fields are also read from paths of many steps."""
        base = self.compile(plan[1])
        reads = [(path, self.compile(sub)) for path, sub in plan[2]]

        def row(value: Any) -> Any:
            value = base(value)
            for path, member in reads:
                value = _convert_at(value, path, member)
            return value

        return row

    def _g(self, plan: _Plan) -> _Convert:
        paths = plan[1]
        chosen = {tag: self.compile(member) for tag, member in plan[2].items()}

        def tagged(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            member = chosen.get(_tag_at(value, paths))
            return value if member is None else member(value)

        return tagged


def _reaches_a_leaf(
    plan: _Plan, plans: dict[str, _Plan], wanted: frozenset[str]
) -> bool:
    seen: set[str] = set()
    stack = [plan]
    while stack:
        item = stack.pop()
        if item is None:
            continue
        if isinstance(item, str):
            if item in wanted:
                return True
            continue
        kind = item[0]
        if kind == "r":
            if item[1] not in seen:
                seen.add(item[1])
                stack.append(plans.get(item[1]))
        elif kind in ("l", "v"):
            stack.append(item[1])
        elif kind in ("u", "t"):
            stack.extend(item[1])
        elif kind == "m":
            stack.extend(item[1].values())
        elif kind == "e":
            stack.extend(item[1].values())
            stack.append(item[2])
        elif kind == "x":
            stack.append(item[1])
            stack.extend(sub for _, sub in item[2])
        else:  # "a" and "g" keep their plans in the third place
            stack.extend(item[2].values())
    return False


def compile_plan(
    schema: Any,
    leaves: dict[str, _Convert] | None = None,
) -> _Convert | None:
    """The function for a schema, or None when it has no place that `leaves`
    does something in. `leaves` is the one table of what is done in each kind
    of place ("d", "p", "b"): the read converts (the default), the write
    check refuses; a kind whose action is `_identity` is not wanted."""
    leaves = leaves or _read_leaves()
    wanted = frozenset(
        kind for kind, act in leaves.items() if act is not _identity
    )
    builder = _Builder()
    plan = builder.build(schema)
    if not _reaches_a_leaf(plan, builder.plans, wanted):
        return None
    return _Compiler(builder.plans, leaves).compile(plan)


def _is_ready(model: Any) -> bool:
    """A Pydantic model whose schema is built."""
    return (
        isinstance(model, type)
        and issubclass(model, BaseModel)
        and bool(getattr(model, "__pydantic_complete__", False))
    )


# The walk (or False: none) of each class
_walks: ClassCache[Any] = ClassCache()
# The write check (or False: none) of each class
_checks: ClassCache[Any] = ClassCache()


def _to_native(
    plan: _Plan,
    definitions: dict[str, _Plan],
    visiting: frozenset[str],
) -> Any:
    """Project a schema plan to the subset `beanie_core.Decoder` compiles
    (`"d"`, `"o"`, `"m"`, `"l"`, `"v"`). Unsupported kinds (`"p"`, `"b"`,
    unions, fixed tuples, recursive cycles, extras, multi-step paths) are
    dropped and left for `bson.decode` / Python validation."""
    if plan is None:
        return None
    if plan in ("d", "D"):
        return "d"
    if plan == "o":
        return "o"
    if isinstance(plan, str):
        return None
    tag = plan[0]
    if tag == "r":
        ref = plan[1]
        if ref in visiting:
            return None
        return _to_native(definitions.get(ref), definitions, visiting | {ref})
    if tag in ("l", "v"):
        inner = _to_native(plan[1], definitions, visiting)
        return None if inner is None else (tag, inner)
    if tag in ("m", "e"):
        fields = {
            key: sub
            for key, value in plan[1].items()
            if (sub := _to_native(value, definitions, visiting)) is not None
        }
        return ("m", fields) if fields else None
    if tag == "x":
        return _to_native(plan[1], definitions, visiting)
    return None


def native_plan(model: Any) -> Any:
    """The native decoder plan of `model`, built from its Pydantic core schema
    via `_Builder`, or None when the model is not ready or has no natively
    decodable places."""
    if not _is_ready(model):
        return None
    builder = _Builder(allow_model_before=False)
    plan = builder.build(model.__pydantic_core_schema__)
    return _to_native(plan, builder.plans, frozenset())


def build_stored_walk(model: Any) -> _Convert | None:
    """The function that turns the values stored in their own types (Decimal128
    in a Decimal place, `bson.Regex` in a `re.Pattern` place) into the Python
    types of the class, or None when the class has no such place (or is not
    ready yet). Kept in a table of its own (False means: none)."""
    cached = _walks.get(model)
    if cached is not None:
        return cast("_Convert | None", cached or None)
    if not _is_ready(model):
        return None
    walk = compile_plan(model.__pydantic_core_schema__)
    _walks.put(model, walk or False)
    return walk


def reset_stored_walk(model: Any) -> None:
    """Forget the stored functions of `model` (its fields changed)."""
    _walks.forget(model)
    _checks.forget(model)


def _consumed(value: Any) -> Any:
    """A place of a bytes pattern takes the regex: a later member of a union
    does not see it."""
    return _TAKEN if type(value) is bson.Regex else value


_TAKEN = object()


def _text_place(name: str) -> _Convert:
    stored = bson.Regex

    def check(value: Any) -> Any:
        # a text pattern is always stored with the UNICODE flag (re.ASCII is
        # refused when the pattern is encoded); a bytes pattern never has it
        if type(value) is stored and not value.flags & re.UNICODE:
            raise ModelError(
                f"{name}: a bytes pattern is written in a field typed "
                "re.Pattern, and it would read back as a text pattern.",
                hint="Type the field re.Pattern[bytes], for example "
                "`pattern: re.Pattern[bytes]`.",
            )
        return value

    return check


def check_written_row(model: Any, row: Any) -> None:
    """Refuse a row that holds a bytes pattern where the class says a text
    pattern (a plain `re.Pattern` or `re.Pattern[str]`): it would read back
    as text. `row` is the row as written, with the keys it is stored under."""
    check = _checks.get(model)
    if check is None:
        # a class that is written is set up (a document of it exists, or
        # init_beanie ran), so its schema is built
        check = compile_plan(
            model.__pydantic_core_schema__,
            {"d": _identity, "p": _text_place(model.__name__), "b": _consumed},
        )
        _checks.put(model, check or False)
    if check and isinstance(row, dict):
        check(row)


def _rows_at(path: str, value: Any) -> list[Any]:
    """The rows that hold `value` at the dotted `path` of an update. A step
    that starts with `$` is a position in a list; a step of digits is a
    position in a list or a key of a dict, and the path text does not say
    which, so both rows are made."""
    rows = [value]
    for step in reversed(path.split(".")):
        if step.startswith("$"):
            rows = [[row] for row in rows]
        elif step.isdigit():
            rows = [shape for row in rows for shape in ([row], {step: row})]
        else:
            rows = [{step: row} for row in rows]
    return rows


# What each operator (and each stage of an update that is a pipeline) writes:
# "path": a value at each dotted path of its body; "item": one item (or the
# items of `$each`) of the list at each path; "row": the body is the new
# document; "root": the new document is `newRoot` of the body. The stages that
# rebuild or add fields are the ones that `_encryption/_rows.py` refuses too.
_UPDATE_OPERATORS = {
    "$set": "path",
    "$setOnInsert": "path",
    "$min": "path",
    "$max": "path",
    "$addFields": "path",
    "$project": "path",
    "$push": "item",
    "$addToSet": "item",
    "$replaceWith": "row",
    "$replaceRoot": "root",
}


def _written_rows(kind: str, body: Any) -> Iterator[Any]:
    """The rows that the body of an operator writes."""
    if kind == "row":
        yield body
    elif kind == "root":
        yield body.get("newRoot") if isinstance(body, dict) else None
    elif isinstance(body, dict):
        for path, value in body.items():
            if kind == "item":
                listed = isinstance(value, dict) and "$each" in value
                value = value["$each"] if listed else [value]
            yield from _rows_at(path, value)


def check_written_update(model: Any, update: Any) -> None:
    """`check_written_row` for an update: the operators and the pipeline
    stages of `_UPDATE_OPERATORS`, for the class and for the classes below it
    in its family (an update of a class can write a document of a child)."""
    classes = (model, *binding.family_of(model).children.values())
    for stage in update if isinstance(update, list) else [update]:
        if not isinstance(stage, dict):
            continue
        for operator, kind in _UPDATE_OPERATORS.items():
            for row in _written_rows(kind, stage.get(operator)):
                for cls in classes:
                    check_written_row(cls, row)


def convert_stored(model: Any, data: Any) -> Any:
    """`data` with the values in the types of the database (a `Decimal128`,
    a `bson.Regex`) turned into the Python types `model` says, for a row that
    is read and for a document an application sends in Extended JSON."""
    walk = _walks.get(model)
    if walk is None:
        walk = build_stored_walk(model)
    if walk and isinstance(data, dict):
        return walk(data)
    return data


def validate_stored(model: Any, data: Any) -> Any:
    """`model.model_validate(data)` for data that comes from the database."""
    from beanie._encryption._rows import decrypt_row

    data = convert_stored(model, decrypt_row(model, data))
    return model.model_validate(data, context=STORED_CONTEXT)
