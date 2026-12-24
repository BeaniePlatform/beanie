"""The distinct duty of a find query: `distinct` and the aggregation that
gives the same values when the query reads through the pipeline. `FindMany`
inherits `DistinctMixin`; the state stays the spec of the query."""

from typing import (
    TYPE_CHECKING,
    Any,
    TypeAlias,
    Unpack,
    cast,
)

from beanie._odm.fields import FieldRef
from beanie._odm.queries.find.base import (
    FindQuery,
    FindQueryResultType,
)
from beanie._odm.queries.find.plan import execute_read
from beanie._odm.queries.find_options import ScopedAggregateOptions, take_scope
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie.exceptions import (
    QueryError,
)

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany

# A stage of an aggregation pipeline.
Stage: TypeAlias = dict[str, Any]


# The options of a find that `distinct()` refuses as an argument, each with
# the reason: the names are the ones of `ReadOptions` that `ScopedDistinctOptions`
# does not have. The value of such an option on the query itself is accepted.
NOT_FOR_DISTINCT: dict[str, str] = {
    "ignore_cache": "distinct never uses the query cache",
    "fetch_links": "set it on the query, find(fetch_links=True).distinct(...)",
    "nesting_depth": "set it on the query, find(fetch_links=True, "
    "nesting_depth=1).distinct(...)",
    "nesting_depths_per_field": "set it on the query, find(fetch_links=True, "
    "nesting_depths_per_field={...}).distinct(...)",
}


class DistinctMixin(FindQuery[FindQueryResultType]):
    """The distinct method of `FindMany`."""

    @wrap_driver_errors
    async def distinct(
        self,
        key: Any,
        **options: Unpack[ScopedAggregateOptions],
    ) -> list[Any]:
        """
        Return the list of distinct values for `key` across matching documents.
        """
        if isinstance(key, FieldRef):
            key = str(key)
        if not isinstance(key, str):
            raise QueryError(
                f"distinct() key must be text (str) or a model field, got {type(key).__name__}",
                hint="Pass a field name or model field, for example query.distinct('category') or query.distinct(Product.category).",
            )
        for name, reason in NOT_FOR_DISTINCT.items():
            if name in options:
                raise QueryError(
                    f"distinct() does not take {name}: {reason}.",
                    hint=f"Leave {name} out of distinct().",
                    code="query_option_refused",
                )
        opts: dict[str, Any] = dict(options)
        session = opts.pop("session", None)
        scoped_spec, driver_options = take_scope(self.spec, opts)
        scoped_query = cast(
            "FindMany[FindQueryResultType]",
            self._with_spec(scoped_spec)._keep_session(session=session),
        )
        # on the scoped query: `with_children` decides which names exist
        scoped_query._check_distinct_name(key)
        return await execute_read(
            scoped_query,
            "distinct",
            key=key,
            driver_options=driver_options,
            session=scoped_query.session,
        )

    def _check_distinct_name(self, key: str) -> None:
        """
        The first part of a distinct key is a name as stored in the database.
        `id` (stored as `_id`) and the Python name of a field with an alias
        are refused with the stored name in the text; a name that no field
        has is left to the server.
        """
        first = key.split(".")[0]
        renamed = self._renamed_names()
        if first in renamed:
            raise QueryError(
                f"distinct: '{first}' is not the name of a stored field, "
                f"the field is stored as '{renamed[first]}': write "
                f"'{renamed[first]}'",
                hint=f"Write the stored name, distinct('{renamed[first]}').",
            )

    @staticmethod
    def _distinct_stages(key: str) -> list[Stage]:
        """
        Pipeline stages that turn the documents into one `_id` per different
        value of `key`, with the rules of the server's distinct command: the
        path is followed through lists of documents at every level, a number
        in the path is a position, a found list is spread one level, a
        missing field adds nothing and a null adds None.
        """
        parts = key.split(".")
        return [
            {"$project": {"_id": 0, "v": _walk("$$ROOT", parts, 0)}},
            {"$unwind": "$v"},
            {"$group": {"_id": "$v"}},
        ]


def _field_of(holder: str, name: str, parts: list[str], depth: int) -> Any:
    """The values found below the field `name` of the document `holder`."""
    variable = f"n{depth + 1}"
    return {
        "$let": {
            "vars": {
                variable: {
                    "$getField": {
                        "field": {"$literal": name},
                        "input": holder,
                    }
                }
            },
            "in": {
                "$cond": [
                    {"$eq": [{"$type": f"$${variable}"}, "missing"]},
                    [],
                    _walk(f"$${variable}", parts, depth + 1),
                ]
            },
        }
    }


def _is_array_position(name: str) -> bool:
    """A part of a path such as "0" is a position in an array. Only plain
    digits that fit the 4 byte index of the server count; "\u00b2" (which
    `isdigit` accepts and `int` refuses) and a number too big for the index
    are names of fields."""
    return name.isascii() and name.isdecimal() and int(name) < 2**31


def _walk(node: str, parts: list[str], depth: int) -> Any:
    """
    An aggregation expression for the list of values that the path
    `parts[depth:]` reaches from `node`.
    """
    if depth == len(parts):
        return {"$cond": [{"$isArray": node}, node, [node]]}
    name = parts[depth]
    element = f"e{depth}"
    in_documents = {
        "$reduce": {
            "input": node,
            "initialValue": [],
            "in": {
                "$concatArrays": [
                    "$$value",
                    {
                        "$let": {
                            "vars": {element: "$$this"},
                            "in": {
                                "$cond": [
                                    {
                                        "$eq": [
                                            {"$type": f"$${element}"},
                                            "object",
                                        ]
                                    },
                                    _field_of(
                                        f"$${element}", name, parts, depth
                                    ),
                                    [],
                                ]
                            },
                        }
                    },
                ]
            },
        }
    }
    in_list: Any = in_documents
    if _is_array_position(name):
        position = f"p{depth}"
        in_list = {
            "$let": {
                "vars": {position: {"$arrayElemAt": [node, int(name)]}},
                "in": {
                    "$cond": [
                        {"$eq": [{"$type": f"$${position}"}, "missing"]},
                        [],
                        _walk(f"$${position}", parts, depth + 1),
                    ]
                },
            }
        }
    return {
        "$switch": {
            "branches": [
                {
                    "case": {"$eq": [{"$type": node}, "array"]},
                    "then": in_list,
                },
                {
                    "case": {"$eq": [{"$type": node}, "object"]},
                    "then": _field_of(node, name, parts, depth),
                },
            ],
            "default": [],
        }
    }
