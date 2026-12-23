"""One cut of a text that says it was cut."""

from typing import Final

CUT_MARK: Final = "..."


def shorten(text: str, limit: int, mark: str = CUT_MARK) -> str:
    """`text` as it is when it has at most `limit` characters, else its start
    with `mark` at the end, `limit` characters in all (the mark alone when the
    limit is smaller than the mark)."""
    if len(text) <= limit:
        return text
    return text[: max(limit - len(mark), 0)] + mark


def comma_list(text: str) -> list[str]:
    """The entries of a comma list, trimmed, with no empty entry."""
    return [
        item for item in (part.strip() for part in text.split(",")) if item
    ]
