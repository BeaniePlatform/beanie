import re
from abc import ABC
from collections.abc import Mapping

from beanie._odm.operators.find import (
    BaseFindOperator,
    is_exact_int,
    refuse_bad_field,
)
from beanie._odm.utils.query_checks import refuse_agg_expr
from beanie.exceptions import QueryError


class BaseFindEvaluationOperator(BaseFindOperator, ABC): ...


class Expr(BaseFindEvaluationOperator):
    """
    `$expr` puts an aggregation expression into a query, so that fields of
    the same document can be compared with each other.

    Example:

    ```python
    class Stock(Document):
        ordered: int
        shipped: int

    Expr({"$gt": ["$ordered", "$shipped"]})
    ```

    The operator produces:

    ```python
    {"$expr": {"$gt": ["$ordered", "$shipped"]}}
    ```

    :param expression: a dict with the aggregation expression

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/expr/>
    """

    def __init__(self, expression: dict):
        if not isinstance(expression, Mapping):
            raise QueryError(
                f"Expr needs a dict expression, got {type(expression).__name__}",
                hint="Pass a dict aggregation expression, for example Expr({'$gt': ['$ordered', '$shipped']}).",
            )
        refuse_agg_expr(expression)
        self._hold(expression=expression)


class JsonSchema(BaseFindEvaluationOperator):
    """
    `$jsonSchema` matches the documents that satisfy a JSON Schema.

    Example:

    ```python
    class Account(Document):
        email: str

    JsonSchema({"required": ["email"]})
    ```

    The operator produces:

    ```python
    {"$jsonSchema": {"required": ["email"]}}
    ```

    :param expression: the JSON Schema, as a dict

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/jsonSchema/>
    """

    def __init__(self, expression: dict):
        if not isinstance(expression, Mapping):
            raise QueryError(
                f"JsonSchema needs a dict schema, got {type(expression).__name__}",
                hint="Pass a dict JSON Schema, for example JsonSchema({'required': ['email']}).",
            )
        self._hold(expression=expression)


class Mod(BaseFindEvaluationOperator):
    """
    `$mod` matches documents where the field divided by `divisor` leaves
    `remainder`.

    Example:

    ```python
    class Ticket(Document):
        number: int

    Mod(Ticket.number, 5, 1)
    ```

    The operator produces:

    ```python
    {"number": {"$mod": [5, 1]}}
    ```

    :param field: the numeric field to divide
    :param divisor: the number the field is divided by
    :param remainder: the remainder that is looked for

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/mod/>
    """

    def __init__(self, field, divisor: int, remainder: int):
        refuse_bad_field("Mod", field)
        if not is_exact_int(divisor):
            raise QueryError(
                f"Mod divisor must be an int, got {type(divisor).__name__}",
                hint="Pass divisor as a non-zero integer, for example Mod(Ticket.number, 5, 1).",
            )
        if divisor == 0:
            raise QueryError(
                "Mod divisor cannot be 0",
                hint="Pass a non-zero integer as divisor, for example Mod(Ticket.number, 5, 1).",
            )
        if not is_exact_int(remainder):
            raise QueryError(
                f"Mod remainder must be an int, got {type(remainder).__name__}",
                hint="Pass remainder as an integer, for example Mod(Ticket.number, 5, 1).",
            )
        self._hold(field=field)
        self._hold(divisor=divisor)
        self._hold(remainder=remainder)


class RegEx(BaseFindEvaluationOperator):
    """
    `$regex` matches documents whose text field matches a regular
    expression.

    Example:

    ```python
    class Author(Document):
        name: str

    RegEx(Author.name, "^mc", "i")
    ```

    The operator produces:

    ```python
    {"name": {"$regex": "^mc", "$options": "i"}}
    ```

    :param field: the text field to search
    :param pattern: the regular expression, as text or a compiled pattern
    :param options: regex flags such as `i` for case insensitive; None
        sends no `$options`

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/regex/>
    """

    def __init__(
        self,
        field,
        pattern: str | re.Pattern[bytes] | re.Pattern[str],
        options: str | None = None,
    ):
        refuse_bad_field("RegEx", field)
        if not isinstance(pattern, (str, re.Pattern)):
            raise QueryError(
                f"RegEx pattern must be a str or re.Pattern, got {type(pattern).__name__}",
                hint="Pass a regex string or compiled re.Pattern, for example RegEx(Author.name, '^mc', 'i').",
            )
        if options is not None and not isinstance(options, str):
            raise QueryError(
                f"RegEx options must be a str or None, got {type(options).__name__}",
                hint="Pass options as a string of regex flags such as 'i', or None.",
            )
        self._hold(field=field)
        self._hold(pattern=pattern)
        self._hold(options=options)


class Text(BaseFindEvaluationOperator):
    """
    `$text` runs a full text search. The collection needs a text index on the
    field that is searched.

    Example:

    ```python
    class Recipe(Document):
        title: str

        class Settings:
            indexes = [[("title", pymongo.TEXT)]]

    Text("sourdough starter", case_sensitive=True)
    ```

    The operator produces:

    ```python
    {
        "$text": {
            "$search": "sourdough starter",
            "$caseSensitive": True,
            "$diacriticSensitive": False,
        }
    }
    ```

    MongoDB docs:
    <https://docs.mongodb.com/manual/reference/operator/query/text/>
    """

    def __init__(
        self,
        search: str,
        *,
        language: str | None = None,
        case_sensitive: bool = False,
        diacritic_sensitive: bool | None = False,
    ):
        """
        Build a full text search.

        :param search: the words to look for
        :param language: the language whose rules the text index uses; None means
            the default language of the index
        :param case_sensitive: match the case of the words; False by default
        :param diacritic_sensitive: match accents and other diacritics; False,
            MongoDB's own default, is written out. None leaves the option out of
            the query; use that on Azure Cosmos DB for MongoDB, which does not
            accept the option
        """
        if not isinstance(search, str):
            raise QueryError(
                f"Text search must be a str, got {type(search).__name__}",
                hint="Pass search words as a string, for example Text('sourdough starter').",
            )
        if language is not None and not isinstance(language, str):
            raise QueryError(
                f"Text language must be a str or None, got {type(language).__name__}",
                hint="Pass language as a string (such as 'english') or None.",
            )
        if not isinstance(case_sensitive, bool):
            raise QueryError(
                f"Text case_sensitive must be a bool, got {type(case_sensitive).__name__}",
                hint="Pass case_sensitive=True or case_sensitive=False.",
            )
        if diacritic_sensitive is not None and not isinstance(
            diacritic_sensitive, bool
        ):
            raise QueryError(
                f"Text diacritic_sensitive must be a bool or None, got {type(diacritic_sensitive).__name__}",
                hint="Pass diacritic_sensitive=True, False, or None.",
            )
        self._hold(search=search)
        self._hold(language=language)
        self._hold(case_sensitive=case_sensitive)
        self._hold(diacritic_sensitive=diacritic_sensitive)


# The `Where` operator (a thin wrapper around MongoDB's `$where`) was
# removed here: `$where` runs its string argument as arbitrary
# server-side JavaScript, so any code path that built that string from
# request/user-controlled data was a remote-code-execution vector by
# construction, not just a footgun. Every other operator in this
# package expresses its query as data (a filter document), never as
# code to evaluate - `$where` was the one exception, and there's no
# safe way to keep offering it. Use one of the other find operators, or
# an `$expr` (`Expr`) aggregation-style expression, instead.
