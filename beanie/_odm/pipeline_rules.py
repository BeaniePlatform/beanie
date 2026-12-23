"""Single source of truth for forbidden JavaScript operators, write stages,
and pipeline safety checks shared by ODM queries, Frame, access validation,
and notebook guards."""

from collections.abc import Iterable, Mapping
from typing import Any

from bson import Code

from beanie._pipeline import (
    WRITE_STAGES,
    is_forbidden_javascript_or_internal_operator,
    is_internal_operator,
)
from beanie.exceptions import OperatorValueError, QueryError

_CODE = "bson.Code"


def refuse_self_holding(value: Any) -> None:
    """
    Raise `QueryError` when a dict, list or tuple of the tree of a value holds
    itself (`c = [1]; c.append(c)`): every walker of a value would recurse
    without end, and the database cannot be sent such a value. The one check,
    made once at the start of each walker, without recursion. A container used
    twice that does not hold itself is fine.
    """
    path: set[int] = set()
    stack: list[tuple[Any, Any]] = [(value, None)]
    while stack:
        node, leave = stack.pop()
        if leave is not None:
            path.discard(leave)
            continue
        if isinstance(node, Mapping):
            children: Iterable[Any] = node.values()
        elif isinstance(node, list | tuple):
            children = node
        else:
            continue
        if id(node) in path:
            raise QueryError(
                "a value that holds itself cannot be sent to the database",
                hint="Build the value without a loop: a list or a dict may "
                "not contain itself.",
            )
        path.add(id(node))
        stack.append((None, id(node)))
        stack.extend((child, None) for child in children)


def _find_javascript(value: Any) -> str | None:
    """First JavaScript operator key (case-insensitive) or `bson.Code` value
    anywhere in a tree of mappings, lists and tuples."""
    if isinstance(value, Code):
        return _CODE
    if isinstance(value, Mapping):
        for key, item in value.items():
            if is_forbidden_javascript_or_internal_operator(key):
                return key
            found = _find_javascript(item)
            if found is not None:
                return found
    elif isinstance(value, list | tuple):
        for item in value:
            found = _find_javascript(item)
            if found is not None:
                return found
    return None


def _find_write_stage(value: Any) -> str | None:
    """First write stage key (`$out`, `$merge`, case-insensitive) anywhere in a
    tree of mappings, lists and tuples."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in WRITE_STAGES:
                return key
            found = _find_write_stage(item)
            if found is not None:
                return found
    elif isinstance(value, list | tuple):
        for item in value:
            found = _find_write_stage(item)
            if found is not None:
                return found
    return None


def refuse_javascript(subject: str, value: Any) -> None:
    """
    Raise `OperatorValueError` when the tree of a value (dicts, lists and
    tuples, any depth) has an operator that runs JavaScript on the server or a
    `bson.Code` value. A value from a caller never may.
    """
    refuse_self_holding(value)
    found = _find_javascript(value)
    if found is not None:
        if is_internal_operator(found):
            raise OperatorValueError(
                f"{subject} got {found}, which is an internal server "
                "operator and is never allowed in an expression.",
                hint="Build the expression from documented Beanie operators, "
                "or send the pipeline to the driver yourself.",
            )
        what = "a bson.Code value" if found == _CODE else found
        raise OperatorValueError(
            f"{subject} got {what}, which runs JavaScript on the "
            "server. Beanie does not allow it in an expression. To "
            "run JavaScript, send the pipeline to the driver "
            "yourself.",
            hint="Build the expression from Beanie operators, or send the pipeline to the driver yourself.",
        )


def refuse_pipeline_writes_and_javascript(
    value: Any, *, where: str = "Frame"
) -> None:
    """
    Raise `QueryError` for any stage that writes data (`$out`, `$merge`) or
    anything that runs JavaScript (`$function`, `$accumulator`, `$where`, or
    `bson.Code`) at any depth in a stage or compiled pipeline.
    """
    refuse_self_holding(value)
    write_stage = _find_write_stage(value)
    if write_stage is not None:
        raise QueryError(
            f"{write_stage} writes data and is not allowed in {where}; "
            "use aggregate() for it",
            hint="Use aggregate() to run a stage that writes data; a Frame only reads.",
        )
    js = _find_javascript(value)
    if js is not None:
        if is_internal_operator(js):
            raise QueryError(
                f"{js} is an internal server operator and is not allowed "
                f"in {where}; use aggregate() for it",
                hint="Use aggregate() for a stage with internal server "
                "operators, or send the pipeline to the driver yourself.",
            )
        raise QueryError(
            f"{js} runs JavaScript on the server and is not allowed "
            f"in {where}; use aggregate() for it",
            hint="Use aggregate() for a stage that runs JavaScript; a Frame refuses it.",
        )
