from collections.abc import Collection, Sequence
from typing import Any, TypeAlias

from beanie._odm.enums import SortDirection
from beanie._odm.fields import FieldRef
from beanie.exceptions import QueryError

Keys = list[tuple[str, SortDirection]]

# One sort key as a caller may give it: a name (a leading "-" or "+" sets the
# direction), a model field, a (name or model field, direction) pair (`-Product.price` is
# one), or a list of these. The one annotation of every call that takes a
# sort; `None` is the default of an argument, not a key.
SortItem: TypeAlias = (
    str | FieldRef[Any] | tuple[str | FieldRef[Any], SortDirection | int]
)
SortKey: TypeAlias = SortItem | list[SortItem]

ALLOWED = (
    "a field name, '+name', '-name', a model field, (name, direction) with "
    "a direction of 1 or -1 (or SortDirection), or a list of these"
)

ID_HINT = (
    "the id of a document is stored as '_id': write '_id' or the model "
    "field (for example Product.id)"
)


def word(direction: SortDirection) -> str:
    return (
        "ascending" if direction == SortDirection.ASCENDING else "descending"
    )


def _pair(item: tuple[Any, ...]) -> tuple[str, SortDirection]:
    if len(item) != 2:
        raise QueryError(
            f"a sort tuple is (field, direction) with a direction of 1 or "
            f"-1, got {item!r}",
            hint="Write the pair as ('price', 1) for ascending or ('price', -1) for descending.",
        )
    name, direction = item
    if isinstance(name, FieldRef):
        name = str(name)
    if not isinstance(name, str):
        raise QueryError(
            f"the field of a sort tuple is a name or a model field, got "
            f"{item!r}",
            hint="Use the name of the field as text or a model field: ('price', 1) or (Product.price, 1).",
        )
    if (
        isinstance(direction, bool)
        or not isinstance(direction, int)
        or direction not in (1, -1)
    ):
        raise QueryError(
            f"a sort tuple is (field, direction) with a direction of 1 or "
            f"-1, got {item!r}",
            hint="Use 1 for ascending or -1 for descending: ('price', -1).",
        )
    if name.lstrip("+-") == "":
        raise QueryError(
            f"a sort tuple needs a field name, got {item!r}",
            hint="Give the name of a field: ('price', -1).",
        )
    return str(name), SortDirection(direction)


def _text(item: str) -> tuple[str, SortDirection]:
    name = str(item)
    if name.startswith("-"):
        direction, name = SortDirection.DESCENDING, name[1:]
    elif name.startswith("+"):
        direction, name = SortDirection.ASCENDING, name[1:]
    else:
        direction = SortDirection.ASCENDING
    if not name:
        raise QueryError(
            f"a sort key needs a field name, got {str(item)!r}; allowed: "
            f"{ALLOWED}",
            hint="Write the name after the sign, for example '-price'.",
        )
    return name, direction


def _one(item: Any) -> tuple[str, SortDirection]:
    if isinstance(item, FieldRef):
        item = str(item)
    if isinstance(item, str):
        return _text(item)
    if isinstance(item, tuple):
        return _pair(item)
    raise QueryError(
        f"a sort key is not a {type(item).__name__}; allowed: {ALLOWED}",
        hint="Pass a field name such as 'price', '-price' for descending, a model field, or a pair ('price', -1).",
    )


def read_keys(
    args: Sequence[Any], stored_names: Collection[str] | None = None
) -> Keys:
    """
    The keys of one `sort(...)` call, in the order given. Every key is
    checked here and a field named twice in the call is an error.
    `stored_names` are the names under which the model stores its fields:
    when it is given, the text `id` is refused unless a field is stored
    under that name.
    """
    keys: Keys = []
    for arg in args:
        if arg is None:
            raise QueryError(
                f"a sort key is None; allowed: {ALLOWED}",
                hint="Pass a field name such as 'price' or '-price', not None.",
            )
        items = arg if isinstance(arg, list) else [arg]
        for item in items:
            name, direction = _one(item)
            if (
                name == "id"
                and stored_names is not None
                and "id" not in stored_names
            ):
                raise QueryError(
                    f"the sort key 'id' is refused: {ID_HINT}",
                    hint="Use '_id' or the model field, for example sort(Product.id).",
                )
            keys.append((name, direction))
    if not keys:
        raise QueryError(
            f"sort needs at least one key; allowed: {ALLOWED}",
            hint="Pass at least one field, for example sort('price') or sort('-price').",
        )
    refuse_repeated(keys)
    return keys


def refuse_repeated(keys: Sequence[tuple[str, Any]]) -> None:
    """A field that the sort names twice is an error that names the field and
    both directions. The one check of a sort call and of the stages of a
    `Cut`."""
    seen: dict[str, SortDirection] = {}
    for name, direction in keys:
        if name in seen:
            raise QueryError(
                f"the sort names the field '{name}' twice "
                f"({word(seen[name])} and {word(direction)}): give each "
                "field once",
                hint="Name each field once; to sort by several fields use different fields, for example sort('country', '-price').",
            )
        seen[name] = direction


def combine(current: Keys, added: Keys, merge: bool) -> Keys:
    """
    The sort after a call. Without `merge` a field that is already in the
    sort is an error. With `merge` the keys of the call go to the end and
    the earlier mention of the same field is dropped.
    """
    if merge:
        replaced = {name for name, _ in added}
        return [key for key in current if key[0] not in replaced] + added
    held = dict(current)
    for name, direction in added:
        if name in held:
            raise QueryError(
                f"the sort already has the field '{name}' "
                f"({word(held[name])}), the new call gives "
                f"{word(direction)}: use clear_sort() to start a new sort "
                "or sort(..., merge=True) to replace the field",
                hint="Call clear_sort() first, or pass merge=True to replace the field.",
            )
    return [*current, *added]
