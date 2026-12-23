"""
The fields a compiled aggregation expression reads.

MongoDB reads a string that starts with one dollar sign in an expression as the
path of a field (`"$total"`). Two dollar signs are a variable (`"$$ROOT"`,
`"$$item"`), and the content of `{"$literal": ...}` is plain data. This module
walks an expression and gives back the field paths in it, nothing else, so a
caller can check that the fields exist.

It only reads, it never changes the expression. It gives a path only where it
is sure: a dictionary key is never a field (it is an operator or a new name),
and anything that is not text, a list or a dictionary has none.
"""

from collections.abc import Iterator, Mapping
from typing import Any

# the operator whose argument is data, not an expression
_LITERAL = "$literal"


def field_references(expression: Any) -> Iterator[str]:
    """
    The field paths an expression reads, without the dollar sign and in the
    order they appear: `{"$add": ["$a", {"$multiply": ["$b.c", 2]}]}` gives
    `a` and `b.c`. A path can come up more than once.
    """
    if isinstance(expression, str):
        path = _path(expression)
        if path is not None:
            yield path
    elif isinstance(expression, Mapping):
        for key, value in expression.items():
            if key == _LITERAL:
                continue
            yield from field_references(value)
    elif isinstance(expression, list | tuple):
        for item in expression:
            yield from field_references(item)


def _path(text: str) -> str | None:
    """The path in a text read as a field, `None` if it is not one."""
    if len(text) < 2 or text[0] != "$" or text[1] == "$":
        return None
    return text[1:]
