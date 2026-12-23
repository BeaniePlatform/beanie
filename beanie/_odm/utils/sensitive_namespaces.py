"""Which stored paths of a collection hold a Sensitive value. The wrapper of
driver errors asks it: a duplicate key error on an index that covers such a
path must not carry the value, and the driver puts the value in the text, in
`details` and in `keyValue` of that error."""

import re
from collections.abc import Mapping
from typing import Any

from pymongo.errors import PyMongoError

from beanie._odm import process_state

# (database name, collection name) -> stored paths that are Sensitive
_PATHS: dict[tuple[str, str], frozenset[str]] = {}

_DUP_KEY = re.compile(r"dup key: \{.*?\}(?=,? full error|$)", re.S)


def register(database: str, collection: str, paths: frozenset[str]) -> None:
    """Remember the stored paths of a collection that are Sensitive (the
    union of the classes that share it)."""
    key = (database, collection)
    _PATHS[key] = _PATHS.get(key, frozenset()) | paths


def clear() -> None:
    """Forget every registered path."""
    _PATHS.clear()


process_state.register(
    "beanie/_odm/utils/sensitive_namespaces.py:_PATHS", clear
)


def _known_names(text: str) -> list[tuple[str, str]]:
    """The registered (database, collection) pairs whose database the text
    names, the longest collection name first."""
    return sorted(
        (key for key in _PATHS if f"collection: {key[0]}." in text),
        key=lambda key: -len(key[1]),
    )


def _covers(paths: frozenset[str], key_pattern: Mapping[str, Any]) -> bool:
    for key in key_pattern:
        for path in paths:
            if (
                key == path
                or key.startswith(path + ".")
                or path.startswith(key + ".")
            ):
                return True
    return False


def _clean(text: str) -> str:
    return _DUP_KEY.sub("dup key: <hidden: Sensitive>", text)


def _clean_item(item: dict[str, Any]) -> None:
    item.pop("keyValue", None)
    item.pop("op", None)  # the document that was written
    for name in ("errmsg", "message"):
        if isinstance(item.get(name), str):
            item[name] = _clean(item[name])


def hide_values(error: BaseException) -> str | None:
    """`_hide` for the error and for every error in its chain (`__cause__`
    and `__context__`): the first place found is returned."""
    place = None
    seen: set[int] = set()
    current: BaseException | None = error
    pending: list[BaseException] = []
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        found = _hide(current)
        place = place or found
        for link in (current.__cause__, current.__context__):
            if link is not None and id(link) not in seen:
                pending.append(link)
        current = pending.pop() if pending else None
    return place


def _hide(error: BaseException) -> str | None:
    """Take the value of a Sensitive field out of a duplicate key error, in
    place (the text, the `args`, `details` and every item of `writeErrors`).
    Return the short place text (`collection c, index i`) when the error was
    changed, else None. A key that is not Sensitive is left as it is."""
    details = getattr(error, "details", None)
    if not isinstance(details, dict):
        return None
    items = [details, *(details.get("writeErrors") or [])]
    place: str | None = None
    for item in items:
        if not isinstance(item, dict) or item.get("code") != 11000:
            continue
        text = str(item.get("errmsg", ""))
        # the names are the registered ones, so a name that holds " index: "
        # or a space is found as it is
        name = next(
            (
                known
                for known in _known_names(text)
                if f"collection: {known[0]}.{known[1]} index: " in text
            ),
            None,
        )
        if name is None:
            continue
        paths = _PATHS.get(name)
        if not paths or not _covers(paths, item.get("keyPattern") or {}):
            continue
        after = text.split(f"collection: {name[0]}.{name[1]} index: ", 1)[1]
        index = after.split(" dup key", 1)[0] or "?"
        place = f"collection {name[1]}, index {index}"
        _clean_item(item)
    if place is None:
        return None
    # the text of the driver holds the values (a bulk error holds the whole
    # details): it is replaced, not cleaned
    text = f"duplicate key error, {place} (the value is hidden: Sensitive)"
    error.args = (text, *error.args[1:])
    if isinstance(error, PyMongoError):
        error._message = text
    return place
