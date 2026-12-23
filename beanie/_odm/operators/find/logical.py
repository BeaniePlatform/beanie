from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, TypeAlias

from beanie._odm.operators.find import BaseFindOperator
from beanie._odm.operators.find.comparison import is_field
from beanie.exceptions import QueryError

# What a logical operator accepts as one of its operands: a query is a
# Mapping (every operator is one). The bool is only here so that the
# refusal of a bool has a type to talk about.
Operand: TypeAlias = Mapping[str, Any] | bool


class Logical(BaseFindOperator, ABC):
    """The node of a logical operator: `operator` (the MongoDB name) and the
    `parts` it joins or negates. `compile_node` builds the dict and compiles
    the parts."""

    operator: str = ""

    @property
    @abstractmethod
    def parts(self) -> tuple[Any, ...]:
        """The operands, in the order they were given."""


def refuse_bools(name: str, conditions: Sequence[Any]) -> None:
    """Refuse a bool among the parts of a filter. It comes from comparing two
    plain values, or from `is`, `in` or `not` on a field.

    :param name: the operator, for the text of the error
    :raises QueryError: a bool is one of the parts
    """
    if any(isinstance(item, bool) for item in conditions):
        raise QueryError(
            f"{name}() needs query expressions such as "
            "Product.price < 10, got a bool",
            hint="A bool comes from comparing two plain values, or from is, in or not on a field. Compare a model field, for example Product.price < 10; join conditions with & and | (or And(...), Or(...)), not with Python and/or.",
        )


def checked_operands(
    name: str, conditions: Sequence[Operand]
) -> list[Mapping[str, Any]]:
    """Refuse the operands that no logical operator can take, at the
    place where the query is built (before, only some of the cases were
    refused and the rest came back from the server as a driver error).

    :param name: the operator, for the text of the error
    :param conditions: the operands
    :return: the operands, now known to be queries
    :raises QueryError: no operand, a bool (it comes from comparing two plain
        values, or from `is`, `in` or `not` on a field), or an operand that
        is not a query
    """
    if not conditions:
        raise QueryError(
            f"{name}() needs at least one query expression, such as "
            "Product.price < 10",
            hint="Pass the conditions as arguments; do not call it with an empty list or no arguments.",
        )
    refuse_bools(name, conditions)
    checked: list[Mapping[str, Any]] = []
    for item in conditions:
        if not isinstance(item, Mapping):
            raise QueryError(
                f"{name}() needs query expressions such as "
                f"Product.price < 10, got {type(item).__name__}",
                hint="Pass comparisons of model fields, for example Product.price < 10, or a dict such as {'price': {'$lt': 10}}.",
            )
        checked.append(item)
    return checked


def joined_with_and(conditions: Sequence[Any]) -> Any:
    """The conditions that Beanie itself puts together (the conditions of
    a find, the filters of a Frame step) as one query: the condition itself
    when it is the only one, else `{"$and": conditions}`. It does not look at
    them: a find takes some values that an `And(...)` of the user does not
    (what a wrong one does is told by the places that read the conditions), and a Frame
    filter may be the bool `True`. A call to `And(...)` is checked by
    `checked_operands`."""
    if len(conditions) == 1:
        return conditions[0]
    return {"$and": list(conditions)}


class _Variadic(Logical):
    """`And`, `Or` and `Nor`: any number of operands."""

    expressions: Any

    def __init__(self, *conditions: Operand):
        self._hold(expressions=list(conditions))

    @property
    def parts(self) -> tuple[Any, ...]:
        return tuple(self.expressions)


class Or(_Variadic):
    """
    `$or` query operator

    Example:

    ```python
    class Product(Document):
        price: float
        category: str

    Or(Product.price<10, Product.category=="Sweets")
    ```

    Will return query object like

    ```python
    {"$or": [{"price": {"$lt": 10}}, {"category": "Sweets"}]}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/or/>
    """

    operator = "$or"


class And(_Variadic):
    """
    `$and` query operator

    Example:

    ```python
    class Product(Document):
        price: float
        category: str

    And(Product.price<10, Product.category=="Sweets")
    ```

    Will return query object like

    ```python
    {"$and": [{"price": {"$lt": 10}}, {"category": "Sweets"}]}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/and/>
    """

    operator = "$and"


class Nor(_Variadic):
    """
    `$nor` query operator

    Example:

    ```python
    class Product(Document):
        price: float
        category: str

    Nor(Product.price<10, Product.category=="Sweets")
    ```

    Will return query object like

    ```python
    {"$nor": [{"price": {"$lt": 10}}, {"category": "Sweets"}]}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/nor/>
    """

    operator = "$nor"


class Not(Logical):
    """
    `$not` query operator

    Example:

    ```python
    class Product(Document):
        price: float
        category: str

    Not(Product.price<10)
    ```

    Will return query object like

    ```python
    {"$not": {"price": {"$lt": 10}}}
    ```

    MongoDB doc:
    <https://docs.mongodb.com/manual/reference/operator/query/not/>
    """

    expression: Any

    def __init__(self, expression: Mapping[str, Any] | bool):
        if isinstance(expression, bool):
            raise QueryError(
                "Not() needs a query expression such as Product.price < 10, got a bool",
                hint="A bool comes from comparing two plain values, or from is, in or not on a field. Pass a model field comparison, for example Not(Product.price < 10).",
            )
        if not isinstance(expression, Mapping):
            raise QueryError(
                f"Not() needs a query expression such as Product.price < 10, got {type(expression).__name__}",
                hint="Pass a model field comparison or a mapping such as {'price': {'$lt': 10}}.",
            )
        for key in expression:
            if not isinstance(key, str) and not is_field(key):
                raise QueryError(
                    f"Not() expression keys must be a model field or str, got {type(key).__name__}",
                    hint="Use a model field such as Product.price or a string field name as the key.",
                )
        self._hold(expression=expression)

    operator = "$not"

    @property
    def parts(self) -> tuple[Any, ...]:
        return (self.expression,)
