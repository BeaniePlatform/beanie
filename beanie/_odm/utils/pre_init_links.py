"""A class with Link or BackLink fields needs `init_beanie` before an object
of it is made: before init the class
knows no link fields, so a link list would not be a `LinkList` and a back link
would not be filled, with no word about it. Now the object is refused."""

import weakref
from typing import Any, get_args, get_origin

from beanie._odm.fields import BackLink, Link
from beanie._odm.utils.typing import get_model_fields
from beanie.exceptions import InitError

_HAS_LINKS: "weakref.WeakKeyDictionary[type, bool]" = (
    weakref.WeakKeyDictionary()
)


def link_kind_in(annotation: Any) -> str | None:
    """Return `'Link'` or `'BackLink'` if one stands anywhere in `annotation`."""
    origin = get_origin(annotation)
    if origin is BackLink or annotation is BackLink:
        return "BackLink"
    if origin is Link or annotation is Link:
        return "Link"
    for arg in get_args(annotation):
        kind = link_kind_in(arg)
        if kind is not None:
            return kind
    return None


def mentions_link(annotation: Any) -> bool:
    """Whether `Link` or `BackLink` stands anywhere in an annotation."""
    return link_kind_in(annotation) is not None


def has_link_fields(cls: type) -> bool:
    """Whether a field of the class is a Link or a BackLink, bare, in a list
    or optional. Worked out once per class."""
    known = _HAS_LINKS.get(cls)
    if known is None:
        known = any(
            mentions_link(field.annotation)
            for field in get_model_fields(cls).values()
        )
        _HAS_LINKS[cls] = known
    return known


def refuse_before_init(cls: type) -> None:
    """Raise InitError for a class with link fields that init_beanie did not
    set up."""
    if has_link_fields(cls):
        raise InitError(
            f"{cls.__name__} has Link or BackLink fields, so init_beanie must "
            "run before an object of it is made",
            hint=f"Call init_beanie with {cls.__name__} in document_models "
            "first, then make the object.",
        )
