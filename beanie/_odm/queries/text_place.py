"""Where `$text` may stand in the filter of a query. MongoDB accepts it only
at the top level of the filter or in a branch of the top-level `$and`, and
not together with a search stage. `get_filter_query` is the one place that
every read and write takes its filter from, so the check is made there,
before a command is sent."""

from typing import Any, NoReturn

from beanie.exceptions import QueryError


def holds_text(part: Any) -> bool:
    """Whether `$text` stands anywhere inside `part`."""
    if isinstance(part, dict):
        return "$text" in part or any(
            holds_text(value) for value in part.values()
        )
    if isinstance(part, list):
        return any(holds_text(item) for item in part)
    return False


def split_text(condition: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    """Split a filter into the parts that hold `$text` (at the top level, or
    as a branch of the top-level `$and`) and the other conditions: the
    top-level keys together are one condition, then each other branch of the
    top-level `$and`."""
    texts: list[Any] = []
    keys: dict[str, Any] = {}
    branches: list[Any] = []
    for key, value in condition.items():
        if key == "$text":
            texts.append({key: value})
        elif key == "$and":
            for branch in value:
                (texts if "$text" in branch else branches).append(branch)
        else:
            keys[key] = value
    return texts, ([keys] if keys else []) + branches


def refuse_misplaced_text() -> NoReturn:
    """The one refusal of a `$text` that stands in a place MongoDB does not
    accept.

    :raises QueryError: always
    """
    raise QueryError(
        "$text can only be at the top level of the filter or in one "
        "branch of the top-level $and, and not together with a "
        "search stage: MongoDB accepts $text only in the first "
        "stage. Move $text to the top level or into a branch of "
        "the top-level $and",
        hint="Move the $text condition to the top level of the filter, or remove the search stage.",
    )


def check_text_place(condition: dict[str, Any]) -> None:
    """Refuse a filter that holds `$text` anywhere but the top level or a
    branch of the top-level `$and`.

    :raises QueryError: `$text` stands inside `$or`, `$nor`, `$not` or a
        nested `$and`
    """
    if holds_text(split_text(condition)[1]):
        refuse_misplaced_text()
