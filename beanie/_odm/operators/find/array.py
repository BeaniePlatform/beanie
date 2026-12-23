from abc import ABC
from collections.abc import Mapping
from typing import Any

from beanie._odm.operators.find import (
    BaseFindOperator,
    is_exact_int,
    refuse_bad_field,
)
from beanie._odm.operators.find.comparison import (
    is_collection,
    refuse_operator_value,
)
from beanie.exceptions import QueryError


class BaseFindArrayOperator(BaseFindOperator, ABC): ...


class All(BaseFindArrayOperator):
    """
    `$all` matches documents whose array field holds every one of the
    given values, in any order and possibly with other elements.

    Example:

    ```python
    class Post(Document):
        tags: list[str]

    All(Post.tags, ["python", "mongo"])
    ```

    The operator produces:

    ```python
    {"tags": {"$all": ["python", "mongo"]}}
    ```

    :param field: the array field
    :param values: the values that must all be present

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/all/>
    """

    def __init__(
        self,
        field,
        values: list,
    ):
        if not is_collection(values) and not isinstance(values, Mapping):
            raise QueryError(
                f"All({field}, ...) needs a list of values, got "
                f"{type(values).__name__}. Example: "
                f'All(Post.tags, ["python", "mongo"]).',
                hint="Pass a list of values, for example All(Post.tags, ['python', 'mongo']).",
            )
        refuse_operator_value(
            f"All({field}, ...)",
            values,
            "Give a list of values; to match an element by a condition use "
            "ElemMatch.",
        )
        for value in values:
            refuse_operator_value(
                f"All({field}, ...)",
                value,
                "To match an element by a condition use ElemMatch, or pass "
                "the whole filter as a dict to find({...}).",
            )
        refuse_bad_field("All", field)
        self._hold(field=field)
        self._hold(values_list=values)


class ElemMatch(BaseFindArrayOperator):
    """
    `$elemMatch` matches documents whose array field has at least one element
    that satisfies the given condition.

    Example:

    ```python
    class Cart(Document):
        prices: List[int]

    ElemMatch(Cart.prices, {"$gt": 20, "$lt": 90})
    ```

    The operator produces:

    ```python
    {"prices": {"$elemMatch": {"$gt": 20, "$lt": 90}}}
    ```

    Give the conditions as one dict or as keywords, not both: both raise
    `QueryError` (2.x dropped the keywords without a word).

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/elemMatch/>
    """

    def __init__(
        self,
        field,
        expression: dict | None = None,
        **conditions: Any,
    ):
        refuse_bad_field("ElemMatch", field)
        self._hold(field=field)

        if expression is None:
            for key, value in conditions.items():
                refuse_operator_value(
                    f"ElemMatch({field}, {key}=...)",
                    value,
                    "Pass a plain value, or pass a dict condition as the "
                    "second argument: ElemMatch(field, {'sku': {'$ne': ...}}).",
                )
            self._hold(expression=conditions)
        elif conditions:
            named = ", ".join(repr(key) for key in conditions)
            raise QueryError(
                "ElemMatch takes a dict or keyword conditions, not both; "
                f"merge the keyword keys ({named}) into the dict",
                hint="Put all conditions in one dict, or all in keyword arguments.",
            )
        elif not isinstance(expression, Mapping):
            raise QueryError(
                f"ElemMatch needs a dict of conditions, got {type(expression).__name__}",
                hint="Pass a dict of conditions, for example ElemMatch(Cart.prices, {'$gt': 20}), or keyword arguments.",
            )
        else:
            self._hold(expression=expression)


class Size(BaseFindArrayOperator):
    """
    `$size` matches documents whose array field has exactly `num`
    elements.

    Example:

    ```python
    class Post(Document):
        tags: list[str]

    Size(Post.tags, 3)
    ```

    The operator produces:

    ```python
    {"tags": {"$size": 3}}
    ```

    :param field: the array field
    :param num: the exact number of elements

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/size/>
    """

    def __init__(
        self,
        field,
        num: int,
    ):
        refuse_bad_field("Size", field)
        if not is_exact_int(num) or num < 0:
            raise QueryError(
                f"Size needs a non-negative integer, got {num!r} ({type(num).__name__})",
                hint="Pass a non-negative integer, for example Size(Post.tags, 3).",
            )
        self._hold(field=field)
        self._hold(num=num)
