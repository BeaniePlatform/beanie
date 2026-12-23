"""The one check of a list parameter: a text where a list is wanted is an error
with a hint, never a list of its letters (a lone `*` among the letters of
`allow="post:*"` would grant everything)."""

from typing import Any

from beanie.exceptions import BeanieError


def _items(value: Any) -> list[str] | None:
    """What a hint shows: a lone text is one item, a collection of texts is
    its items; anything else has nothing to show."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set, frozenset)) and all(
        isinstance(item, str) for item in value
    ):
        return list(value)
    return None


def check_list(
    name: str,
    value: Any,
    error: type[BeanieError],
    *,
    exact: bool = False,
    example: str = "post:read",
) -> None:
    """Raise `error` (a Beanie error, which takes `hint=`) when `value` is a
    text or bytes. With `exact`, only a list or tuple of texts is accepted
    (a `Role`); otherwise any other collection passes."""
    refused = isinstance(value, (str, bytes)) or (
        exact
        and (
            not isinstance(value, (list, tuple))
            or not all(isinstance(item, str) for item in value)
        )
    )
    if not refused:
        return
    items = _items(value)
    shown = (
        ", ".join(repr(item) for item in items)
        if items
        else f"'{example}', ..."
    )
    raise error(
        f"{name} must be a list{' (or tuple) of texts' if exact else ''}, "
        f"got {type(value).__name__}",
        hint=f"Write {name}=[{shown}].",
    )
