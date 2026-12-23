"""
Read Beanie and Frame code as text, without running it.

A client may write its question as one line of Beanie code, for example
`Order.find(Order.status == "paid").frame().group_by(Order.country)
.agg(n=Count())`, or by collection name, `frame("orders").filter({...})`.
This module turns that text into a `Query`: a collection and the same
aggregation pipeline the code gives when a person runs it.

The text is never run. It is parsed into a syntax tree and walked here, node
by node, and only a short list of things goes through:

- names: the models that were given, the `Frame` class, `frame` and `col`
  (collections and fields by name), the accumulators of `beanie.agg` and the
  filter operators of `beanie.operators`;
- calls: the methods of a fixed list on the kind of object they are called on;
- values: text, numbers, `True`, `False`, `None`, lists, tuples and objects
  with text keys, a one-argument `lambda` for the branches of a facet, and
  the comparisons and arithmetic of fields.

Everything else is refused with the place and what is allowed: imports,
attribute names that start with an underscore, comprehensions, `**` and
`*`, f-strings, `getattr`, `raw_stage`. The allowed calls go to the real
builders (`PipelineBuilder`, `Frame`, the find queries), so there is no
second implementation of any step. The pipeline that comes out is checked by
the gate of the data service like any other.
"""

from __future__ import annotations

import ast
import inspect
import operator
import time
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from beanie import agg
from beanie import operators as find_operators
from beanie._odm.fields import FieldRef, raw_ref
from beanie._odm.operators.find.comparison import FieldPath
from beanie._odm.queries.find.base import FindQuery
from beanie._odm.queries.find.many import FindMany
from beanie._odm.queries.frame import Frame
from beanie._odm.queries.pipeline import (
    FrameBucketBy,
    FrameGroupBy,
    PipelineBuilder,
)
from beanie.exceptions import BeanieError
from beanie.exceptions._explore import CodeError
from beanie.platform.explore._errors import suggestion
from beanie.platform.explore._spec import (
    INT64_MAX,
    INT64_MIN,
    Query,
    beyond_int64,
    parse_query,
)
from beanie.platform.explore._steps import STEPS

MAX_CODE_CHARS = 4_000
MAX_NODES = 600
MAX_CODE_NESTING = 24  # how deep the code may nest calls and terms
MAX_SECONDS = 2.0


class Limits(BaseModel):
    """Sandbox limits for `read_code`: source length, AST nodes, nesting
    depth, and wall-clock time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_chars: int = Field(default=MAX_CODE_CHARS, ge=1, strict=True)
    max_nodes: int = Field(default=MAX_NODES, ge=1, strict=True)
    max_depth: int = Field(default=MAX_CODE_NESTING, ge=1, strict=True)
    max_seconds: float = Field(
        default=MAX_SECONDS, ge=0.0, allow_inf_nan=False, strict=True
    )


_AGG_NAMES = tuple(
    name
    for name in agg.__all__
    if isinstance(getattr(agg, name), type)
    and name not in ("Accumulator", "Expression", "WindowExpr")
)
_OPERATORS = (
    "And",
    "Or",
    "Nor",
    "Not",
    "Eq",
    "NE",
    "GT",
    "GTE",
    "LT",
    "LTE",
    "In",
    "NotIn",
    "Exists",
    "RegEx",
    "ElemMatch",
    "All",
    "Size",
)


def _plain(value: Any) -> Any:
    """The value with every field reference as its text, so the pipeline the
    code made holds plain data only."""
    if isinstance(value, FieldRef | FieldPath):
        return str(value)
    if isinstance(value, Mapping):
        # a key stays as it is (a field reference becomes its text); a key
        # that is not text never gets here, visit_Dict refuses it
        return {
            (str(key) if isinstance(key, FieldRef) else key): _plain(inner)
            for key, inner in value.items()
        }
    if isinstance(value, list | tuple):
        return [_plain(inner) for inner in value]
    return value


@dataclass(frozen=True)
class Vocabulary:
    """What the reader accepts by name, for the help page."""

    steps: tuple[str, ...]
    functions: tuple[str, ...]
    operators: tuple[str, ...]


def vocabulary() -> Vocabulary:
    return Vocabulary(
        steps=tuple(sorted(STEPS)),
        functions=tuple(sorted(_AGG_NAMES)),
        operators=tuple(_OPERATORS),
    )


_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
}
_OTHER_SIDE = frozenset({"join", "lookup"})
_PLAIN = (str, int, float, bool, type(None), list, tuple, dict)


class NamedBuilder(PipelineBuilder):
    """A `Frame` by collection name: the steps, no model class."""

    def __init__(self, collection: str = "") -> None:
        super().__init__()
        self.collection = collection

    def _own_collection(self) -> str:
        return self.collection


class _Module:
    """The name `agg` in the code: only the accumulators are reachable."""


_OPERATOR_HINT = (
    "Read the reason in the message. Fields take + - * / & | and "
    "== != < <= > >= with values of a fitting kind, for example "
    'col("age") > 18.'
)

# what a name of the code can stand for without being a value: a class, a
# function, a method or a module (`Sum`, `col`, `agg`, a lambda) takes no
# operator
_NOT_VALUES = (
    type,
    types.FunctionType,
    types.BuiltinFunctionType,
    types.MethodType,
    types.ModuleType,
    _Module,
)


class _Reader:
    def __init__(
        self,
        models: Mapping[str, type[Any]],
        collection: str | None,
        limits: Limits,
    ) -> None:
        self.models = dict(models)
        self.collection = collection
        self.limits = limits
        self.nodes = 0
        self.deadline = 0.0
        self.names: dict[str, Any] = {
            "frame": self._frame,
            "col": self._col,
            "Frame": self._frame_of_model,
            **{name: getattr(agg, name) for name in _AGG_NAMES},
            **{name: getattr(find_operators, name) for name in _OPERATORS},
            "agg": _Module(),
        }
        # the only classes the code may call: the aggregations and the filter
        # operators themselves, by identity
        self.classes = (
            *(getattr(agg, name) for name in _AGG_NAMES),
            *(getattr(find_operators, name) for name in _OPERATORS),
        )
        # the only functions the code may call by name, by identity (a
        # field is a str that compares to anything, so `in` is not safe)
        self.functions = (
            self.names["frame"],
            self.names["col"],
            self.names["Frame"],
        )

    # ------------------------------------------------------------- the entry

    def read(self, source: Any) -> Query:
        if not isinstance(source, str) or not source.strip():
            raise CodeError(
                "the code is empty",
                hint='Write one expression, for example frame("orders")'
                '.filter({"plan": "pro"}).',
            )
        if len(source) > self.limits.max_chars:
            raise CodeError(
                f"the code is too long ({len(source)} characters, at most "
                f"{self.limits.max_chars})",
                hint="Send a shorter piece of code: build the query from fewer "
                "steps.",
            )
        try:
            tree = ast.parse(source.strip(), mode="eval")
        except SyntaxError as error:
            raise CodeError(
                f"the code cannot be read: {error.msg} (line "
                f"{error.lineno or 1}, column {error.offset or 1})",
                hint="Fix the line and column named in the message: the code "
                "must be one valid Python expression.",
            ) from error
        except (
            ValueError,
            RecursionError,
            MemoryError,
            OverflowError,
        ) as error:
            raise CodeError(
                "the code is too large or too deep",
                hint="Split the query into smaller parts: fewer nested calls and fewer terms in one expression.",
            ) from error
        self.deadline = time.monotonic() + self.limits.max_seconds
        try:
            value = self.node(tree.body, 0, {})
        except (RecursionError, MemoryError, OverflowError) as error:
            raise CodeError(
                "the code is too large or too deep",
                hint="Split the query into smaller parts: fewer nested calls and fewer terms in one expression.",
            ) from error
        return self.query_of(value)

    def query_of(self, value: Any) -> Query:
        if isinstance(value, NamedBuilder):
            collection = value.collection
            pipeline = value.get_aggregation_pipeline()
        elif isinstance(value, Frame):
            collection = value.document_model.beanie_model.collection_name
            pipeline = value.get_aggregation_pipeline()
        elif isinstance(value, FindMany):
            # through the Frame: it keeps the sort, skip, limit and the links
            try:
                frame = value.frame()
            except BeanieError as error:
                raise CodeError(
                    f"the call does not fit: {error}",
                    hint="Find takes filters: a dict, a comparison of "
                    "fields or an operator.",
                ) from error
            collection = frame.document_model.beanie_model.collection_name
            pipeline = frame.get_aggregation_pipeline()
        else:
            raise CodeError(
                "the code must make a query, not a value",
                hint="Start from a model or a collection, for example "
                'frame("orders") or Order.find(...).frame().',
            )
        pipeline = _plain(pipeline)
        self.check_values(pipeline)
        return parse_query({"collection": collection, "pipeline": pipeline})

    def check_values(self, value: Any) -> None:
        """Only plain data may be left in the pipeline the code made."""
        if isinstance(value, Mapping):
            for inner in value.values():
                self.check_values(inner)
        elif isinstance(value, list | tuple):
            for inner in value:
                self.check_values(inner)
        elif not (value is None or type(value) in _PLAIN):
            raise CodeError(
                "the code made a value that a pipeline cannot hold "
                f"({type(value).__name__})",
                hint="Use text, numbers, lists and objects as values.",
            )

    # -------------------------------------------------------------- the walk

    def node(self, node: ast.AST, depth: int, scope: Mapping[str, Any]) -> Any:
        self.nodes += 1
        if self.nodes > self.limits.max_nodes or depth > self.limits.max_depth:
            raise CodeError(
                "the code is too large or too deep",
                hint="Split the query into smaller parts: fewer nested calls and fewer terms in one expression.",
            )
        if time.monotonic() >= self.deadline:
            raise CodeError(
                f"the code took too long to read (more than "
                f"{self.limits.max_seconds} seconds)",
                hint="Send a simpler piece of code: fewer steps and fewer nested "
                "calls.",
            )
        method = getattr(self, "visit_" + type(node).__name__, None)
        if method is None:
            raise self.refuse(node, _describe(node))
        return method(node, depth + 1, scope)

    def refuse(
        self,
        node: ast.AST,
        what: str,
        hint: str | None = None,
        why: str | None = None,
    ) -> CodeError:
        place = f"line {getattr(node, 'lineno', 1)}, column {getattr(node, 'col_offset', 0) + 1}"
        return CodeError(
            f"{what} is not allowed{f': {why}' if why else ''} ({place})",
            hint=hint
            or "Allowed: calls of the Frame steps, models, fields, "
            "accumulators (Sum, Count, ...), text, numbers, lists, objects "
            "and comparisons. Nothing else is run.",
        )

    def visit_Constant(
        self, node: ast.Constant, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        if isinstance(node.value, bytes | complex) or node.value is Ellipsis:
            raise self.refuse(node, "this kind of value")
        if beyond_int64(node.value):
            raise self.refuse(
                node,
                "a whole number outside int64",
                hint=f"Use a whole number from {INT64_MIN} to {INT64_MAX}.",
            )
        return node.value

    def visit_List(
        self, node: ast.List, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        return [self.node(item, depth, scope) for item in node.elts]

    def visit_Tuple(
        self, node: ast.Tuple, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        return tuple(self.node(item, depth, scope) for item in node.elts)

    def visit_Dict(
        self, node: ast.Dict, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        found: dict[str, Any] = {}
        for key, value in zip(node.keys, node.values, strict=True):
            if not isinstance(key, ast.Constant) or not isinstance(
                key.value, str
            ):
                raise self.refuse(
                    key or node, "an object key that is not text"
                )
            found[key.value] = self.node(value, depth, scope)
        return found

    def visit_Name(
        self, node: ast.Name, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        if node.id in scope:
            return scope[node.id]
        if node.id in self.models:
            return self.models[node.id]
        if node.id in self.names:
            return self.names[node.id]
        known = [*self.models, "frame", "col", "Frame", "agg"]
        raise self.refuse(
            node,
            f"the name '{node.id}'",
            hint="Names: "
            + ", ".join(known)
            + ", the accumulators (Sum, Count, ...) and the filter operators."
            + suggestion(node.id, [*known, *_AGG_NAMES, *_OPERATORS]),
        )

    def visit_Attribute(
        self, node: ast.Attribute, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        base = self.node(node.value, depth, scope)
        return self.attribute(node, base)

    def attribute(self, node: ast.Attribute, base: Any) -> Any:
        name = node.attr
        if name.startswith("_"):
            raise self.refuse(node, f"the attribute '{name}'")
        if isinstance(base, _Module):
            if name in _AGG_NAMES:
                return getattr(agg, name)
            raise self.refuse(
                node,
                f"agg.{name}",
                hint="These agg functions exist: "
                + ", ".join(_AGG_NAMES)
                + "."
                + suggestion(name, _AGG_NAMES),
            )
        if isinstance(base, FieldRef):
            return self.field_attribute(node, base)
        if isinstance(base, type):
            if name in _model_fields(base):
                try:
                    return getattr(base, name)
                except AttributeError as error:
                    raise self.refuse(
                        node,
                        f"the field '{name}' of {base.__name__}",
                        hint="Call init_beanie with "
                        f"{base.__name__} first, so that its fields can be "
                        "used.",
                    ) from error
            if name in _methods_of(base):
                return _Method(base, name)
            raise self.refuse(
                node,
                f"the field '{name}' of {base.__name__}",
                hint="Fields: " + ", ".join(sorted(_model_fields(base))) + ".",
            )
        return _Method(base, name)

    def field_attribute(self, node: ast.Attribute, base: FieldRef[Any]) -> Any:
        """
        The nested field `name` of a field. A field is not a `str`, so the
        names of the methods of `str` (`count`, `index`, `title`) are fields
        like any other; a name the model does not declare is refused.
        """
        name = node.attr
        try:
            return getattr(base, name)
        except (AttributeError, BeanieError) as error:
            raise self.refuse(
                node,
                f"the field '{name}' of '{base}'",
                hint="Write the full path of the field, for example "
                'col("customer.country").',
            ) from error

    def visit_Call(
        self, node: ast.Call, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        for argument in node.args:
            if isinstance(argument, ast.Starred):
                raise self.refuse(argument, "an argument with *")
        for keyword in node.keywords:
            if keyword.arg is None:
                raise self.refuse(keyword.value, "an argument with **")
        function = self.node(node.func, depth, scope)
        args = [self.node(item, depth, scope) for item in node.args]
        kwargs = {
            str(k.arg): self.node(k.value, depth, scope) for k in node.keywords
        }
        if isinstance(function, _Method):
            if function.name == "find":
                for keyword in node.keywords:
                    if keyword.arg not in _FIND_KEYWORDS:
                        raise self.refuse(
                            keyword.value,
                            f"the argument '{keyword.arg}' of find",
                            hint="The find call takes filters and these keywords: "
                            + ", ".join(_FIND_KEYWORDS)
                            + ". Others do nothing in a query.",
                        )
            for keyword in node.keywords:
                if str(keyword.arg).startswith("_"):
                    raise self.refuse(
                        keyword.value,
                        f"a column named '{keyword.arg}'",
                        hint="A name that starts with an underscore is "
                        "refused (it clashes with the id of MongoDB). Name "
                        "the column differently, for example order_id.",
                    )
            if function.name in _OTHER_SIDE:
                args = [self.other_side(node, item) for item in args[:1]] + (
                    args[1:]
                )
                kwargs = {
                    k: self.other_side(node, v) for k, v in kwargs.items()
                }
            function = self.method(node, function)
        elif isinstance(function, type):
            # the class itself, not a class of the same name (a model called
            # Count is a model, and is never built from the text of a client)
            if not any(function is allowed for allowed in self.classes):
                what, why, hint = self._called_class(function)
                raise self.refuse(node, what, hint, why)
        elif not any(function is allowed for allowed in self.functions):
            # a lambda, a result of a call, a text: only the calls above
            raise self.refuse(node, "a call of this value")
        self.bind(function, args, kwargs)
        try:
            return function(*args, **kwargs)
        except CodeError:
            raise
        except (MemoryError, RecursionError, OverflowError) as error:
            raise CodeError(
                "the code is too large or too deep",
                hint="Split the query into smaller parts: fewer nested calls and fewer terms in one expression.",
            ) from error
        except BeanieError as error:
            raise CodeError(
                f"the call does not fit: {error}",
                hint=self.call_hint(function),
            ) from error

    @staticmethod
    def _called_class(
        function: type[Any],
    ) -> tuple[str, str | None, str | None]:
        """What to say of a call of a class that the code may not call: a
        model that has the name of an aggregation or an operator is that
        model here (the name stands for it), and is never built from the text
        of a client."""
        name = function.__name__
        if name in _AGG_NAMES:
            return (
                f"calling {name}",
                f"{name} is a model here, not the aggregation",
                f"Write agg.{name}() for the aggregation, or give the model "
                "another name.",
            )
        if name in _OPERATORS:
            return (
                f"calling {name}",
                f"{name} is a model here, not the filter operator",
                "Give the model another name; a model is read with "
                "Frame(Model), never called.",
            )
        return f"calling {name}", None, None

    def bind(
        self, function: Any, args: list[Any], kwargs: dict[str, Any]
    ) -> None:
        """A call with a wrong number of arguments or a wrong keyword is a
        refusal made before the call, so that a TypeError from inside the
        function is never taken for it."""
        try:
            signature = inspect.signature(function)
        except ValueError:  # a callable without a signature
            return
        try:
            signature.bind(*args, **kwargs)
        except TypeError as error:
            raise CodeError(
                f"the call does not fit: {error}",
                hint=self.call_hint(function),
            ) from error

    @staticmethod
    def call_hint(function: Any) -> str:
        name = getattr(function, "__name__", "")
        if name in _OPERATORS and name in _AGG_NAMES:
            return (
                f"{name}(...) here is the filter operator. For the "
                f"expression write agg.{name}(...)."
            )
        return "Check the arguments against the Frame documentation."

    def other_side(self, node: ast.Call, value: Any) -> Any:
        """A `frame("name")` given to join or lookup is read as its name."""
        if not isinstance(value, NamedBuilder):
            return value
        if value.get_aggregation_pipeline():
            raise self.refuse(
                node,
                "a frame with steps as the other side of a join",
                hint="Join and lookup take a collection name (or "
                'frame("name") without steps); do the steps on the other '
                "collection with a pipeline.",
            )
        return value.collection

    def method(self, node: ast.Call, method: _Method) -> Any:
        base, name = method.base, method.name
        allowed = _methods_of(base)
        if name not in allowed:
            hint = "Calls here: " + ", ".join(sorted(allowed))
            if name == "agg":
                hint = (
                    "agg(...) comes after group_by, time_bucket or bucket. "
                    "For totals over all rows write "
                    'frame("name").group_by().agg(n=Count()).'
                )
            raise self.refuse(node, f"the call '{name}'", hint=hint)
        return getattr(base, name)

    def visit_Compare(
        self, node: ast.Compare, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        if len(node.ops) != 1 or type(node.ops[0]) not in _COMPARE:
            raise self.refuse(
                node, "this comparison", hint="Use one of == != < <= > >=."
            )
        left = self.node(node.left, depth, scope)
        right = self.node(node.comparators[0], depth, scope)
        self.need_field(node, left, right)
        return self.operate(_COMPARE[type(node.ops[0])], left, right)

    def visit_BinOp(
        self, node: ast.BinOp, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        if type(node.op) not in _BINARY:
            raise self.refuse(node, "this operator", hint="Use + - * / & |.")
        left = self.node(node.left, depth, scope)
        right = self.node(node.right, depth, scope)
        self.need_field(node, left, right)
        return self.operate(_BINARY[type(node.op)], left, right)

    @staticmethod
    def operate(operation: Callable[..., Any], *operands: Any) -> Any:
        """An operator on fields; one a field does not support is a refusal."""
        for operand in operands:
            if isinstance(operand, _NOT_VALUES):
                raise CodeError(
                    "the call does not fit: "
                    f"{getattr(operand, '__name__', type(operand).__name__)} "
                    "is not a value that an operator takes",
                    hint=_OPERATOR_HINT,
                )
        try:
            return operation(*operands)
        except BeanieError as error:
            raise CodeError(
                f"the call does not fit: {error}",
                hint=_OPERATOR_HINT,
            ) from error

    def visit_UnaryOp(
        self, node: ast.UnaryOp, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        if not isinstance(node.op, ast.USub | ast.Invert):
            raise self.refuse(node, "this operator")
        operand = node.operand
        if (
            isinstance(node.op, ast.USub)
            and isinstance(operand, ast.Constant)
            and type(operand.value) is int
            and operand.value == -INT64_MIN
        ):
            return INT64_MIN  # the smallest int64 is written as a negation
        value = self.node(node.operand, depth, scope)
        if isinstance(node.op, ast.USub) and type(value) in (int, float):
            if beyond_int64(-value):
                raise self.refuse(
                    node,
                    "a whole number outside int64",
                    hint=f"Use a whole number from {INT64_MIN} to "
                    f"{INT64_MAX}.",
                )
            return -value  # a negative number is a plain number
        self.need_field(node, value, value)
        return self.operate(
            operator.neg if isinstance(node.op, ast.USub) else operator.invert,
            value,
        )

    def need_field(self, node: ast.AST, left: Any, right: Any) -> None:
        """Arithmetic and comparison are for fields, not for plain values."""
        if type(left) in _PLAIN and type(right) in _PLAIN:
            raise self.refuse(
                node,
                "an operation on plain values",
                hint="Operators are for fields and expressions, such as "
                "Order.total > 10.",
            )

    def visit_Lambda(
        self, node: ast.Lambda, depth: int, scope: Mapping[str, Any]
    ) -> Any:
        args = node.args
        if (
            len(args.args) != 1
            or args.vararg
            or args.kwarg
            or args.kwonlyargs
            or args.defaults
            or args.posonlyargs
        ):
            raise self.refuse(
                node,
                "this lambda",
                hint="A lambda has one argument: lambda f: f.count('n').",
            )
        name = args.args[0].arg

        def branch(value: Any) -> Any:
            return self.node(node.body, depth, {**scope, name: value})

        return branch

    # ----------------------------------------------------------- the names

    def _frame(self, collection: Any = None) -> NamedBuilder:
        if collection is None and self.collection:
            return NamedBuilder(self.collection)
        if not isinstance(collection, str) or not collection:
            raise CodeError(
                'frame takes the name of a collection, frame("orders")',
                hint='Write the name as text: frame("orders"), or leave the brackets empty when the collection is already chosen.',
            )
        return NamedBuilder(collection)

    def _col(self, path: Any) -> FieldRef[Any]:
        if not isinstance(path, str) or not path or path.startswith("$"):
            raise CodeError(
                'col takes a field path without $, col("customer.country")',
                hint='Write a field path as text, like col("customer.country"); a name with $ is an operator, not a field.',
            )
        return raw_ref(str(path))

    def _frame_of_model(self, model: Any) -> Frame[Any]:
        if model not in self.models.values():
            raise CodeError(
                "Frame takes one of the given models",
                hint="Pass one of the models given to this call, not a class of your own.",
            )
        given = set(self.models.values())
        closed = [
            field
            for field, link in (model.beanie_links.fields or {}).items()
            if link.document_class not in given
        ]
        if closed:
            # the field names only: the model that a link leads to may be one
            # the reader may not know of
            raise CodeError(
                f"Frame({model.__name__}) opens the links "
                f"{', '.join(closed)}, and not every model they lead to is "
                "one you can read",
                hint="Read the collection itself with "
                f'frame("{model.beanie_model.collection_name}"), which '
                "leaves the links as they are stored.",
            )
        return Frame(model)


@dataclass(frozen=True, slots=True)
class _Method:
    """An attribute that is a call to come: checked when it is called."""

    base: Any
    name: str


# The keywords of `find` that the reader honours: the sort, skip and limit
# are kept by the Frame made from the find, and with_children adds the child
# classes to the filter. The others (session, projection_model, fetch_links,
# ...) have no effect on the pipeline (the Frame always opens the links).
_FIND_KEYWORDS = ("sort", "skip", "limit", "with_children")


def _model_fields(model: type[Any]) -> set[str]:
    fields = getattr(model, "model_fields", None)
    return set(fields) if isinstance(fields, dict) else set()


def _methods_of(base: Any) -> frozenset[str]:
    if isinstance(base, type):
        return frozenset({"find"})
    if isinstance(base, FindQuery):
        return frozenset({"find", "frame"})
    if isinstance(base, FrameGroupBy | FrameBucketBy):
        return frozenset({"agg"})
    if isinstance(base, PipelineBuilder):
        return STEPS
    if isinstance(
        base,
        agg.Accumulator
        | agg.Rank
        | agg.DenseRank
        | agg.RowNumber
        | agg.Shift
        | agg.ExpMovingAvg,
    ):
        return frozenset({"over"})
    return frozenset()


def _describe(node: ast.AST) -> str:
    return {
        "Import": "an import",
        "ImportFrom": "an import",
        "ListComp": "a comprehension",
        "SetComp": "a comprehension",
        "DictComp": "a comprehension",
        "GeneratorExp": "a generator",
        "JoinedStr": "an f-string",
        "Subscript": "an index or slice",
        "IfExp": "a condition",
        "BoolOp": "and / or (use & and |)",
        "Await": "await",
        "NamedExpr": "an assignment",
        "Starred": "a star argument",
        "Set": "a set",
    }.get(type(node).__name__, f"this kind of code ({type(node).__name__})")


def read_code(
    source: Any,
    *,
    models: Mapping[str, type[Any]] | None = None,
    collection: str | None = None,
    limits: Limits | None = None,
) -> Query:
    """
    The query that `source` stands for, without running it.

    `models` maps the names the code may use to Beanie documents.
    `collection` is the collection to read when the code starts with `frame()`
    with empty brackets, for example `frame().filter({...}).limit(5)`.
    `limits` caps source length, AST nodes, nesting depth and read time;
    defaults to `Limits()`.
    """
    resolved = Limits() if limits is None else limits
    if not isinstance(resolved, Limits):
        raise CodeError(
            f"limits must be a Limits instance, got {type(resolved).__name__}",
            hint="Pass Limits(...) or omit limits to use the defaults.",
        )
    return _Reader(models or {}, collection, resolved).read(source)
