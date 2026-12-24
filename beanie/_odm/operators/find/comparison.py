from collections.abc import Iterable, Mapping
from typing import Any, TypeGuard

from bson import Code
from pydantic import BaseModel

from beanie._odm.operators.find import BaseFindOperator, refuse_bad_field
from beanie._odm.pipeline_rules import refuse_javascript, refuse_self_holding
from beanie._text import shorten
from beanie.exceptions import OperatorValueError, QueryError, StateError


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    """Return `value` as a mapping if it is one or dumps to one (Pydantic
    models with `by_alias=True`, including `RootModel` and `extra='allow'`)."""
    if isinstance(value, Mapping):
        return value
    if isinstance(value, BaseModel):
        dumped = value.model_dump(by_alias=True)
        if isinstance(dumped, Mapping):
            return dumped
    return None


def is_operator_dict(value: Any) -> bool:
    """
    Whether a value is a dict (or Pydantic model dumping to a dict) with a
    key that starts with `$` on its top level. MongoDB reads it as operators,
    not as a value, whatever type the field has.
    """
    mapping = _as_mapping(value)
    return mapping is not None and any(
        isinstance(key, str) and key.startswith("$") for key in mapping
    )


def refuse_operator_value(subject: str, value: Any, hint: str) -> None:
    """
    Raise `OperatorValueError` when the value is a dict (or Pydantic model
    dumping to a dict) with a `$` key. The text names the keys, not the
    value: it comes from a caller and may be long or hold data.
    """
    mapping = _as_mapping(value)
    if mapping is None or not is_operator_dict(mapping):
        return
    keys = [
        shorten(key, 40)
        for key in mapping
        if isinstance(key, str) and key.startswith("$")
    ]
    shown = ", ".join(keys[:5]) + (", ..." if len(keys) > 5 else "")
    raise OperatorValueError(
        f"{subject} got a dict with a key that starts with $ ({shown}). "
        f"MongoDB reads it as an operator, not as a value, so it would "
        f"select rows by that operator instead of comparing. {hint}",
        hint="Pass a plain value, or write the operator on the field, for example Product.price > 5.",
    )


_ID_HINT = "Pass the document id value directly without $-prefixed keys."


def id_filter(subject: str, document_id: Any) -> dict[str, Any]:
    """Build a single-document `{"_id": document_id}` filter after verifying
    `document_id` cannot be interpreted by MongoDB as a query operator."""
    refuse_operator_value(subject, document_id, _ID_HINT)
    return {"_id": document_id}


def safe_value(subject: str, value: Any, hint: str) -> Any:
    """
    A value from a caller as an expression of the database reads it. The
    database evaluates a dict member by member and a list item by item, so the
    whole tree is checked: a dict with a `$` key (at any depth) and code that
    runs on the server are refused, a text that starts with `$` becomes
    `{"$literal": text}`, a field or an expression is its reference. What is
    left is data.
    """
    refuse_self_holding(value)
    return _safe_value(subject, value, hint)


def _safe_value(subject: str, value: Any, hint: str) -> Any:
    from beanie._odm.expressions import AggExpr, WindowExpr

    if isinstance(value, AggExpr):
        return value.expr
    if is_field(value):
        return field_path(value)
    if isinstance(value, WindowExpr):
        return value  # a Frame step puts it in a column
    if isinstance(value, BaseModel):
        return _safe_value(subject, value.model_dump(by_alias=True), hint)
    if isinstance(value, Mapping):
        refuse_javascript(subject, value)
        refuse_operator_value(subject, value, hint)
        return {
            key: _safe_value(subject, item, hint)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_safe_value(subject, item, hint) for item in value]
    if isinstance(value, Code):
        refuse_javascript(subject, value)
    if isinstance(value, str) and value.startswith("$"):
        return {"$literal": value}
    return value


_EQ_HINT = (
    "Use In, NE, GT, GTE, LT or LTE for such a comparison, or pass the "
    "whole filter as a dict to find({...})."
)


def is_field(value: Any) -> bool:
    """Whether a value is a field of a model, such as `Product.price`."""
    from beanie._odm.fields.reference import FieldRef

    return isinstance(value, FieldRef)


class FieldPath(str):
    """
    The reference `"$path"` that was made from a field of a model. It is the
    text the database reads, and it keeps the model the field belongs to
    (`owner`), so a Frame can still tell whose field a compiled expression
    reads. It equals the plain text.
    """

    owner: Any = None


def make_field_path(text: str, owner: Any) -> FieldPath:
    """The text `"$path"` that remembers the model of its field."""
    path = FieldPath(text)
    path.owner = owner
    return path


def field_path(value: Any) -> str:
    """`"$path"` for a field of a model or a name as text: the reference
    keeps the model of a field (`FieldPath`), a plain name stays plain."""
    text = f"${value}"
    owner = _field_owner(value)
    return make_field_path(text, owner) if owner is not None else text


def _field_owner(value: Any) -> Any:
    if is_field(value):
        return value._owner
    return None


def _family_collection(owner: Any) -> str | None:
    try:
        return owner.beanie_model.collection_name
    except StateError:  # a class init_beanie has not set up: not known
        return None


def refuse_other_model(field: Any, other: Any) -> None:
    """A comparison of two fields reads both from one row, so both must
    belong to one model: the same class, a child and its root, or any two
    classes of one collection."""
    if not (is_field(field) and is_field(other)):
        return
    first, second = field._owner, other._owner
    if first is None or second is None or first is second:
        return
    if issubclass(first, second) or issubclass(second, first):
        return
    names = (_family_collection(first), _family_collection(second))
    if names[0] is not None and names[0] == names[1]:
        return
    raise QueryError(
        f"{first.__name__}.{field} is compared with "
        f"{second.__name__}.{other}, a field of another model: both sides "
        "of a comparison are read from one row",
        hint="Compare fields of one model, or use a link and fetch_links=True "
        "to reach the other document.",
    )


def column_operand(other: Any) -> Any:
    """
    What the database reads as the other side of a comparison of columns: a
    field as a reference to it, arithmetic of fields (an `AggExpr`) as its
    compiled form. None for a plain value, which is compared as a value.
    """
    if is_field(other):
        return field_path(other)
    from beanie._odm.expressions import AggExpr, WindowExpr

    if isinstance(other, AggExpr):
        return other.expr
    if isinstance(other, WindowExpr):
        return other
    return None


class Compare(BaseFindOperator):
    """The node of a comparison of a field with a value or with another
    field: `field`, `other` and the MongoDB `operator`. The operators `Eq`,
    `GT`, `In` ... are the nodes of the family; `compile_node` builds the
    dict of the database."""

    field: Any
    other: Any
    operator = ""

    def __init__(
        self,
        field,
        other,
    ) -> None:
        refuse_bad_field(type(self).__name__, field)
        refuse_operator_value(f"A comparison of {field}", other, _EQ_HINT)
        refuse_other_model(field, other)
        self._hold(field=field)
        self._hold(other=other)


class Eq(Compare):
    """
    `equal` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    Eq(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": 2}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/eq/>
    """

    def __bool__(self) -> bool:
        """
        The truth of a comparison of two fields is "the same field", so
        `field in fields`, `list.index` and equal lists of fields keep
        working. For any non-field value (including `str`) a comparison is a
        query expression and has no truth value.
        """
        if is_field(self.other):
            return str(self.field) == str(self.other)
        raise _no_truth_value(self.field, self.other)


def _no_truth_value(field: Any, other: Any) -> QueryError:
    return QueryError(
        f"The comparison of {field} with {other!r} has no truth value",
        hint="To check a field name against text, use str(field) (for "
        "example str(Product.price) in [...]); to combine query conditions, "
        "use & / | or And(...) / Or(...).",
    )


class _RangeOperator(Compare):
    """`$gt`, `$gte`, `$lt`, `$lte`. Python reads `1 < Product.price < 5` as
    `(1 < price) and (price < 5)` and asks the truth of the first part: it
    has none, so the first bound would be lost without a word."""

    field: Any

    def __bool__(self) -> bool:
        raise QueryError(
            f"The comparison of {self.field} has no truth value: a chained "
            "comparison such as 1 < Product.price < 5 keeps only its second "
            "bound",
            hint="Write the bounds apart: And(Product.price > 1, "
            "Product.price < 5), or (Product.price > 1) & (Product.price < 5).",
        )


class GT(_RangeOperator):
    """
    `$gt` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    GT(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": {"$gt": 2}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/gt/>
    """

    operator = "$gt"


class GTE(_RangeOperator):
    """
    `$gte` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    GTE(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": {"$gte": 2}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/gte/>
    """

    operator = "$gte"


def is_collection(value: Any) -> TypeGuard[Iterable[Any]]:
    """Whether a value is a collection of values (a list, a tuple, a set, a
    range, the keys of a dict, a generator), not a text, bytes, a dict or a
    scalar."""
    return isinstance(value, Iterable) and not isinstance(
        value, str | bytes | bytearray | Mapping
    )


class _ListOperator(Compare):
    """`In` and `NotIn`: the other side is a list of values or a column."""

    def __init__(self, field, other) -> None:
        if column_operand(other) is None and not is_collection(other):
            raise QueryError(
                f"{type(self).__name__}({field}, ...) needs a list of "
                f"values, got {type(other).__name__}. Example: "
                f"{type(self).__name__}(Product.price, [2, 3, 4]).",
                hint=f"Pass a list of values, for example {type(self).__name__}(Product.price, [2, 3, 4]).",
            )
        super().__init__(field, other)


class In(_ListOperator):
    """
    `$in` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    In(Product.price, [2, 3, 4])
    ```

    Will return query object like

    ```python
    {"price": {"$in": [2, 3, 4]}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/in/>
    """

    operator = "$in"


class NotIn(_ListOperator):
    """
    `$nin` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    NotIn(Product.price, [2, 3, 4])
    ```

    Will return query object like

    ```python
    {"price": {"$nin": [2, 3, 4]}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/nin/>
    """

    operator = "$nin"


class LT(_RangeOperator):
    """
    `$lt` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    LT(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": {"$lt": 2}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/lt/>
    """

    operator = "$lt"


class LTE(_RangeOperator):
    """
    `$lte` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    LTE(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": {"$lte": 2}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/lte/>
    """

    operator = "$lte"


class NE(Compare):
    """
    `$ne` query operator

    Example:

    ```python
    class Product(Document):
        price: float

    NE(Product.price, 2)
    ```

    Will return query object like

    ```python
    {"price": {"$ne": 2}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/ne/>
    """

    operator = "$ne"

    def __bool__(self) -> bool:
        """For two fields: true when they are different fields. For any
        non-field value (including `str`), raises `QueryError`."""
        if is_field(self.other):
            return str(self.field) != str(self.other)
        raise _no_truth_value(self.field, self.other)
