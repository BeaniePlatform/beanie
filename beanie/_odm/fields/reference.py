"""A reference to a field of a model: `Order.price`, `Order.customer.country`,
`Order.tags["x"]`, `Order.cards[0].number`.

A `FieldRef` is not a `str`. It records the root class and the segments that
were written, and asks the field plan of beanie-core (`FieldPlan.resolve`) for
the stored path, so a typo (`Order.customer.countri`) is an error at the
attribute, with a hint, and find and Frame agree on every path. `str(ref)` is
the stored path, `{Order.price: 1}` works as a dict key, and the comparison
operators build query operators, as `ExpressionField` did.
"""

from __future__ import annotations

import re
import threading
import weakref
from typing import TYPE_CHECKING, Any, Generic, TypeVar, overload
from weakref import WeakKeyDictionary

from beanie._odm.enums import SortDirection
from beanie._odm.expressions import RefusedOperators
from beanie._odm.utils.core_loader import load_core
from beanie._odm.utils.field_shapes import class_key, describe
from beanie.exceptions import QueryError, UnknownFieldError, UsageError

if TYPE_CHECKING:
    from beanie_core import FieldPlan, Resolution

T = TypeVar("T")

Segment = tuple[str, Any]

# The positional operators of an update: a segment that is the `$`, the `$[]`
# or the `$[name]` of MongoDB. The plan of beanie-core knows a position; these
# three walk like a position and only the stored path is written with the
# operator.
_OPERATOR = {"matched": "$", "each": "$[]", "filter": "$[{}]"}
_ARRAY_FILTER_NAME = re.compile(r"[a-z][A-Za-z0-9]*")


_HANDLE_OF: WeakKeyDictionary[type, FieldHandle] = WeakKeyDictionary()


def handle_of(model: type) -> FieldHandle | None:
    """The field plan that a class was registered in by `init_beanie`, or
    None for a class that was not set up. It is kept off the class: a class
    of the user gets only the references of its fields."""
    return _HANDLE_OF.get(model)


class FieldHandle:
    """The field plan of the models of one `init_beanie` call. The classes
    register as they are set up; the plan is built from them when a
    reference first needs it, and again when another class registers."""

    def __init__(self) -> None:
        # The classes are held weakly: a class that the program drops (a
        # model made inside a function, a test) is not kept alive here. Two
        # local classes with the same module and qualified name in one call
        # have the same key, so the last one registered replaces the other.
        self._classes: weakref.WeakValueDictionary[str, type] = (
            weakref.WeakValueDictionary()
        )
        self._plan: FieldPlan | None = None
        self._lock = threading.RLock()

    def register(self, model: type) -> None:
        with self._lock:
            self._classes[class_key(model)] = model
            _HANDLE_OF[model] = self
            self._plan = None

    def model_of(self, key: str) -> type | None:
        return self._classes.get(key)

    @property
    def plan(self) -> FieldPlan:
        with self._lock:
            plan = self._plan
            if plan is None:
                plan = load_core().FieldPlan(
                    describe(list(self._classes.values()))
                )
                self._plan = plan
            return plan


def _operator_text(kind: str, value: Any) -> str:
    return _OPERATOR[kind].format(value)


def _as_position(segments: tuple[Segment, ...]) -> list[Segment]:
    """The segments for the plan: an operator walks as the position 0."""
    return [
        ("pos", 0) if kind in _OPERATOR else (kind, value)
        for kind, value in segments
    ]


def _written(segments: tuple[Segment, ...]) -> str:
    out = ""
    for kind, value in segments:
        if kind == "attr":
            out += f".{value}"
        elif kind in _OPERATOR:
            out += f".{_operator_text(kind, value)}"
        elif kind == "key":
            out += f"[{value!r}]"
        else:
            out += f"[{value}]"
    return out


def raw_ref(path: str) -> FieldRef[Any]:
    """A reference made of a text: nothing is checked, a name or a key after
    it is added to the path as written. A module function, not a method:
    every name on a `FieldRef` is a field of the model (`Order.meta.raw`)."""
    return FieldRef(None, "", (), name=path, text=path)


def _positional(
    helper: str, field: Any, kind: str, value: Any = None
) -> FieldRef[Any]:
    if not isinstance(field, FieldRef):
        raise UsageError(
            f"{helper}() takes the field of a list of a class, such as "
            f"{helper}(Order.cards), got {type(field).__name__}",
            hint=f"Write {helper}(Order.cards).number with the class, "
            "not an object.",
        )
    return field._extend((kind, value))


@overload
def matched(field: FieldRef[list[T]]) -> FieldRef[T]: ...


@overload
def matched(field: list[T]) -> FieldRef[T]: ...


def matched(field: Any) -> FieldRef[Any]:
    """The first element of a list that the filter of the update matched, the
    `$` of MongoDB: `matched(Order.cards).number` is `cards.$.number`."""
    return _positional("matched", field, "matched")


@overload
def each(field: FieldRef[list[T]]) -> FieldRef[T]: ...


@overload
def each(field: list[T]) -> FieldRef[T]: ...


def each(field: Any) -> FieldRef[Any]:
    """Every element of a list, the `$[]` of MongoDB: `each(Order.cards)
    .number` is `cards.$[].number`."""
    return _positional("each", field, "each")


@overload
def where(field: FieldRef[list[T]], name: str) -> FieldRef[T]: ...


@overload
def where(field: list[T], name: str) -> FieldRef[T]: ...


def where(field: Any, name: str) -> FieldRef[Any]:
    """The elements of a list that an array filter named `name` picks, the
    `$[name]` of MongoDB: `where(Order.cards, "c").number` is
    `cards.$[c].number`. The filter itself goes to the update as
    `array_filters=[{"c.number": {"$gt": 4}}]`."""
    if not isinstance(name, str) or not _ARRAY_FILTER_NAME.fullmatch(name):
        raise UsageError(
            f"where() needs a name that starts with a small letter and has "
            f"only letters and digits, got {name!r}",
            hint='Example: where(Order.cards, "c") and '
            'array_filters=[{"c.number": {"$gt": 4}}].',
        )
    return _positional("where", field, "filter", name)


@overload
def ref(field: FieldRef[T]) -> FieldRef[T]: ...


@overload
def ref(field: T) -> FieldRef[T]: ...


def ref(field: Any) -> FieldRef[Any]:
    """The reference to a field, typed for a checker: `ref(Order.price)` is a
    `FieldRef[Decimal]` in mypy and pyright. At run time it returns what it
    is given, the reference that `Order.price` already is; a value that is not
    a reference (`ref(order.price)`, a field of an object) is refused."""
    if not isinstance(field, FieldRef):
        raise UsageError(
            f"ref() takes the field of a class, such as Order.price, "
            f"got {type(field).__name__}",
            hint="Write ref(Order.price) with the class, not an object.",
        )
    return field


class FieldRef(RefusedOperators, Generic[T]):
    """A reference to a field of a model, or to a path written as a string
    (`raw_ref("a.b")`, not checked). A `FieldRef` has no public method or
    property: every name after it is a field of the model. `FieldRef("a.b")`
    is `raw_ref("a.b")`, which keeps the old `ExpressionField("a.b")` of 2.x
    working through the alias."""

    __slots__ = (
        "_class_key",
        "_handle",
        "_name",
        "_resolved",
        "_segments",
        "_stored_path",
        "_text",
    )

    def __init__(
        self,
        handle: FieldHandle | str | None,
        class_key_: str = "",
        segments: tuple[Segment, ...] = (),
        name: str = "",
        text: str | None = None,
    ) -> None:
        if isinstance(handle, str):  # FieldRef("a.b"), the old spelling
            name = text = handle
            self._handle: FieldHandle | None = None
        else:
            self._handle = handle
        self._class_key = class_key_
        self._segments = segments
        self._name = name
        self._text = text
        self._resolved: Resolution | None = None
        self._stored_path: str | None = None

    # ------------------------------------------------------------ the plan

    def _resolution(self) -> Resolution | None:
        if self._handle is None:
            return None
        if self._resolved is None:
            plan_error = load_core().PlanError
            try:
                self._resolved = self._handle.plan.resolve(
                    self._class_key, _as_position(self._segments)
                )
            except plan_error as error:
                code, message = error.args
                written = f"{self._name}{_written(self._segments)}"
                raise UnknownFieldError(
                    f"{written}: {message}",
                    code,
                    hint="Check the spelling and the kind of each part of the path (field, dict key, list position) against the fields of the model.",
                    field=written,
                ) from None
        return self._resolved

    def _extend(self, segment: Segment) -> FieldRef[Any]:
        if self._handle is None:
            base = self._text or ""
            part = (
                _operator_text(*segment)
                if segment[0] in _OPERATOR
                else str(segment[1])
            )
            return raw_ref(f"{base}.{part}" if base else part)
        longer: FieldRef[Any] = FieldRef(
            self._handle,
            self._class_key,
            (*self._segments, segment),
            self._name,
        )
        longer._resolution()  # a wrong name is an error here, not later
        return longer

    @property
    def _owner(self) -> type | None:
        """The Document or View whose field this path starts from, or None
        for a path made by hand. A Frame refuses a field whose owner is not
        one of its models; `find()` ignores it."""
        if self._handle is None:
            return None
        return self._handle.model_of(self._class_key)

    @property
    def _stored(self) -> str:
        if self._stored_path is not None:
            return self._stored_path
        resolved = self._resolution()
        if resolved is None or self._handle is None:
            return self._text or ""
        stored = resolved.stored_path
        walked = _as_position(self._segments)
        # an operator is written over the position 0 that the plan walked:
        # the stored path up to it ends with that 0 (last one first, so the
        # offsets of the others stay)
        for index in reversed(range(len(walked))):
            kind, value = self._segments[index]
            if kind not in _OPERATOR:
                continue
            upto = self._handle.plan.resolve(
                self._class_key, walked[: index + 1]
            ).stored_path
            stored = (
                stored[: len(upto) - 1]
                + _operator_text(kind, value)
                + stored[len(upto) :]
            )
        self._stored_path = stored
        return stored

    @property
    def _names(self) -> list[str]:
        """The names that can follow this reference."""
        if self._handle is None:
            return []
        return self._handle.plan.names_at(
            self._class_key, list(self._segments)
        )

    # --------------------------------------------------------- the access

    def __getattr__(self, name: str) -> FieldRef[Any]:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._extend(("attr", name))

    def __getitem__(self, key: Any) -> FieldRef[Any]:
        if isinstance(key, bool) or not isinstance(key, (str, int)):
            raise QueryError(
                f"a subscript of a field takes a text (a key of a dict) or an "
                f"integer (a position in a list), got {key!r}",
                hint="Example: Order.tags['x'] for a key of a dict, "
                "Order.cards[0] for a position in a list.",
            )
        if isinstance(key, int):
            if key < 0:
                raise QueryError(
                    f"a list position in a field reference cannot be negative, "
                    f"got {key}",
                    hint="Use a non-negative integer index starting at 0, "
                    "for example Order.cards[0].",
                )
            return self._extend(("pos", key))
        if not key:
            raise QueryError(
                "a dict key in a field reference cannot be empty",
                hint="Pass a non-empty string key, for example Order.tags['x'].",
            )
        if "." in key:
            raise QueryError(
                f"a dict key in a field reference cannot contain '.', got {key!r}",
                hint="Dotted paths separate nested levels in MongoDB, so a key "
                "containing '.' cannot be addressed by subscript.",
            )
        if key.startswith("$"):
            raise QueryError(
                f"a dict key in a field reference cannot start with '$', got {key!r}",
                hint="MongoDB reserves a leading '$' for operators, so a key "
                "starting with '$' cannot be addressed by subscript.",
            )
        return self._extend(("key", key))

    def __dir__(self) -> list[str]:
        try:
            names = self._names
        except (UnknownFieldError, ValueError):
            names = []
        return sorted({*super().__dir__(), *names})

    # -------------------------------------------------------- as a string

    def __str__(self) -> str:
        return self._stored

    def __repr__(self) -> str:
        return f"FieldRef({self._stored!r})"

    def __format__(self, spec: str) -> str:
        return format(self._stored, spec)

    def __hash__(self) -> int:
        return hash(self._stored)

    def __copy__(self) -> FieldRef[T]:
        return self

    def __deepcopy__(self, memo: Any) -> FieldRef[T]:
        return self

    def __reduce__(self) -> Any:
        return (raw_ref, (self._stored,))

    def _agg(self) -> Any:
        from beanie._odm.expressions import AggExpr
        from beanie._odm.operators.find.comparison import make_field_path

        return AggExpr(make_field_path(f"${self._stored}", self._owner))

    # The comparison dunders build query operators instead of returning a
    # bool, which is the point of the class, so they are typed as Any.
    def __eq__(self, other: object) -> Any:
        from beanie._odm.operators.find.comparison import Eq

        # Between two fields this is a column comparison as well; as a bool
        # it says whether they are the same field (see `Eq.__bool__`).
        return Eq(field=self, other=other)

    def __gt__(self, other: Any) -> Any:
        from beanie._odm.operators.find.comparison import GT

        return GT(field=self, other=other)

    def __ge__(self, other: Any) -> Any:
        from beanie._odm.operators.find.comparison import GTE

        return GTE(field=self, other=other)

    def __lt__(self, other: Any) -> Any:
        from beanie._odm.operators.find.comparison import LT

        return LT(field=self, other=other)

    def __le__(self, other: Any) -> Any:
        from beanie._odm.operators.find.comparison import LTE

        return LTE(field=self, other=other)

    def __ne__(self, other: object) -> Any:
        from beanie._odm.operators.find.comparison import NE

        return NE(field=self, other=other)

    # `a > 1 & b < 5` is read by Python as `a > (1 & b) < 5`: a number is the
    # left side of `&` (or `|`) and this field the right one. A field alone is
    # never a comparison, so the call is refused with the same hint as
    # `(a > 1) & b < 5` instead of a bare TypeError.
    def __rand__(self, other: Any) -> Any:
        from beanie._odm.operators.find import precedence_error

        raise precedence_error("&", self)

    def __ror__(self, other: Any) -> Any:
        from beanie._odm.operators.find import precedence_error

        raise precedence_error("|", self)

    def __and__(self, other: Any) -> Any:
        from beanie._odm.operators.find import precedence_error

        raise precedence_error("&", self)

    def __or__(self, other: Any) -> Any:
        from beanie._odm.operators.find import precedence_error

        raise precedence_error("|", self)

    def __invert__(self) -> Any:
        raise QueryError(
            "a field has no operator '~'",
            hint="Use Not(...) around a comparison, for example "
            "Not(Order.flag == True).",
        )

    def __len__(self) -> int:
        raise QueryError(
            "a field has no len()",
            hint="Use agg.Size(Order.tags) for the length of a list in an "
            "expression, or agg.Length(Order.name) for a text.",
        )

    def __bool__(self) -> bool:
        return True

    def __contains__(self, item: Any) -> bool:
        raise QueryError(
            "a field does not support 'in'",
            hint="Use In(Order.tier, [...]) in a query, or "
            "agg.Contains(Order.tier, 'x') for a text in an expression.",
        )

    def __iter__(self) -> Any:
        raise QueryError(
            "a field cannot be iterated",
            hint="Use agg.At(Order.tags, 0) for an element of a list in an "
            "expression, or Order.tags[0] for a position in a query.",
        )

    def __pos__(self) -> tuple[FieldRef[T], SortDirection]:
        return self, SortDirection.ASCENDING

    def __neg__(self) -> tuple[FieldRef[T], SortDirection]:
        return self, SortDirection.DESCENDING

    def __mul__(self, other: Any) -> Any:
        return self._agg() * other

    def __rmul__(self, other: Any) -> Any:
        return self._agg() * other

    def __add__(self, other: Any) -> Any:
        return self._agg() + other

    __radd__ = __add__

    def __sub__(self, other: Any) -> Any:
        return self._agg() - other

    def __rsub__(self, other: Any) -> Any:
        return self._agg().__rsub__(other)

    def __truediv__(self, other: Any) -> Any:
        return self._agg() / other

    def __rtruediv__(self, other: Any) -> Any:
        return self._agg().__rtruediv__(other)
