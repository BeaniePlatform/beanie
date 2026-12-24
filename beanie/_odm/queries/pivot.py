"""
The stages of a pivot, and the check that its columns do not clash.

The values of `on` become the names of the columns of the result, so two of
them must not give one name: a value that equals the name of the index
column, a missing value and null or the text `(none)`, `1` and `"1"`. Which
values there are is known only from the data, so the check is a question to
the server before the rows are read. `pivot_checks` finds the pivots in the
stages that are about to run, whoever built them (a Frame, a saved query, code
written as text); `check_pivots` of `commands.py` asks each of them with one
small aggregate, and `run_aggregate` calls it. The stages are made in one place
(`pivot_tail`) and found again by comparing with what that place makes, so a
stage that only looks like a pivot is not one.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from beanie.exceptions import MalformedQueryError

NONE_COLUMN = "(none)"

_KEYS = "$keys"


def _name_of(column: str) -> dict[str, Any]:
    """The name of the result column that a value of `column` makes."""
    return {"$ifNull": [{"$toString": f"${column}"}, NONE_COLUMN]}


def pivot_tail(row: str, column: str) -> list[dict[str, Any]]:
    """The two stages that turn the rows `{row, column, value}` into one row
    for each value of `row`, with one field for each value of `column`."""
    return [
        {
            "$group": {
                "_id": f"${row}",
                "pairs": {"$push": {"k": _name_of(column), "v": "$value"}},
            }
        },
        {
            "$replaceWith": {
                "$mergeObjects": [
                    {"$arrayToObject": "$pairs"},
                    {row: "$_id"},
                ]
            }
        },
    ]


def _clash(row: str) -> dict[str, Any]:
    """True for a group whose columns clash: a column named like the index
    column, or two values of `on` with one column name."""
    return {
        "$or": [
            {"$in": [{"$literal": row}, _KEYS]},
            {
                "$ne": [
                    {"$size": _KEYS},
                    {"$size": {"$setUnion": [_KEYS, []]}},
                ]
            },
        ]
    }


@dataclass(frozen=True)
class PivotCheck:
    """The question for one pivot: the stages that give a row when its columns
    clash, and the collection to ask (None: the one of the pipeline)."""

    row: str
    stages: tuple[Mapping[str, Any], ...]
    collection: str | None = None

    def error(self) -> MalformedQueryError:
        return MalformedQueryError(
            "pivot: the values of `on` must give different column names, "
            f"and none may equal the index column '{self.row}'; two of them "
            "clash here (a value that equals the index name, a missing value "
            f"and null or the text '{NONE_COLUMN}', or 1 and '1'). Polars "
            "refuses the same case; rename the index or filter the value",
            hint="Rename the index column or filter the clashing value out "
            "of `on`.",
        )


def _dig(value: Any, *path: str | int) -> Any:
    """What stands at `path` in nested dictionaries and lists, None if the
    shape is another one."""
    for step in path:
        if isinstance(step, int):
            if not isinstance(value, list) or step >= len(value):
                return None
            value = value[step]
        else:
            if not isinstance(value, Mapping) or step not in value:
                return None
            value = value[step]
    return value


def _read_tail(
    stages: Sequence[Mapping[str, Any]], at: int
) -> tuple[str, str] | None:
    """The index and the `on` names when `stages[at:at + 2]` are the stages
    of a pivot."""
    if at + 1 >= len(stages):
        return None
    cells = _dig(stages[at + 1], "$replaceWith", "$mergeObjects", 1)
    source = _dig(
        stages[at], "$group", "pairs", "$push", "k", "$ifNull", 0, "$toString"
    )
    if not (isinstance(cells, Mapping) and cells):
        return None
    if not (isinstance(source, str) and source.startswith("$")):
        return None
    row, column = str(next(iter(cells))), source[1:]
    if list(stages[at : at + 2]) == pivot_tail(row, column):
        return row, column
    return None


def _keys_of(
    before: Sequence[Mapping[str, Any]], row: str, column: str
) -> list[Mapping[str, Any]]:
    """The stages in front of a pivot's tail, cut down to the one thing the
    check needs: the distinct pairs of (index, text of the value of `on`),
    without the accumulator that the pivot makes the cells of."""
    names = {
        "_id": 0,
        row: f"$_id.{row}",
        column: f"$_id.{column}",
    }
    if len(before) >= 2 and before[-1] == {
        "$project": {**names, "value": "$value"}
    }:
        group = before[-2].get("$group")
        if isinstance(group, Mapping) and set(group) == {"_id", "value"}:
            return [
                *before[:-2],
                {"$group": {"_id": group["_id"]}},
                {"$project": names},
            ]
    return [*before]


def pivot_checks(
    stages: Sequence[Mapping[str, Any]],
    before: Sequence[Mapping[str, Any]] = (),
    collection: str | None = None,
) -> list[PivotCheck]:
    """The checks of every pivot in `stages`, also in the branches of a
    `$facet` and the pipeline of a `$unionWith`. `before` are the stages that
    come in front of `stages` (the input of a facet)."""
    found: list[PivotCheck] = []
    for at, stage in enumerate(stages):
        if not isinstance(stage, Mapping):
            continue
        read = _read_tail(stages, at)
        if read is not None:
            row, column = read
            found.append(
                PivotCheck(
                    row,
                    (
                        *_keys_of([*before, *stages[:at]], row, column),
                        {
                            "$group": {
                                "_id": f"${row}",
                                "keys": {"$push": _name_of(column)},
                            }
                        },
                        {"$match": {"$expr": _clash(row)}},
                        {"$limit": 1},
                        {"$project": {"_id": 1}},
                    ),
                    collection,
                )
            )
        facet = stage.get("$facet")
        if isinstance(facet, Mapping):
            for branch in facet.values():
                found += pivot_checks(
                    branch, [*before, *stages[:at]], collection
                )
        union = stage.get("$unionWith")
        if (
            isinstance(union, Mapping)
            and union.get("pipeline")
            and isinstance(union.get("coll"), str)
        ):
            # a union with no `coll` reads documents it makes itself: there
            # is no collection to ask about
            found += pivot_checks(union["pipeline"], (), union["coll"])
    return found
