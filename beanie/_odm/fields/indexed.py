"""Index marks and index descriptions (module D of the contract).

`Indexed` marks one field for a single field index: `Annotated[T, Indexed(...)]`
holds the pair `(index type, pymongo options)` under the name `_indexed`. The
call `Indexed(T, ...)` of 2.x is deprecated and returns that same form.
`IndexModelField` describes an index and compares it with what the database
reports.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema
from pydantic_core.core_schema import CoreSchema
from pymongo import ASCENDING, IndexModel

from beanie._deprecation import warn_deprecated
from beanie.exceptions import UsageError

logger = logging.getLogger(__name__)

# the parts of an index document that are not options of the index
_NOT_OPTIONS = ("key", "v")


@dataclass(frozen=True)
class IndexedAnnotation:
    _indexed: tuple[Any, dict[str, Any]]
    from_call: bool = field(default=False, compare=False)


def Indexed(
    typ: Any = None, index_type: Any = ASCENDING, **pymongo_kwargs: Any
) -> Any:
    """
    Mark a field for a single field index.

    The main form has no type: the result is an `IndexedAnnotation` to put
    in `Annotated[type, Indexed(...)]`. With a type it is the deprecated
    form of 2.x: it warns and returns `Annotated[type, IndexedAnnotation]`,
    no class is built (a future release removes it). Either way
    the mark is the pair `(index_type, pymongo_kwargs)`. The keywords are the
    options of the pymongo index (`unique=True`, `name=...`).
    """
    pair = (index_type, pymongo_kwargs)
    if typ is None:
        return IndexedAnnotation(pair)
    warn_deprecated(
        "Indexed(type, ...)", "Annotated[type, Indexed(...)]", stacklevel=2
    )
    return Annotated[typ, IndexedAnnotation(pair, from_call=True)]


def _freeze(value: Any) -> Any:
    """A hashable form of an option value (dicts and lists made hashable)."""
    if isinstance(value, Mapping):
        return frozenset((key, _freeze(item)) for key, item in value.items())
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    return value


def _whole_direction(direction: Any) -> Any:
    """pymongo may report a direction as a float (`1.0`); an index is
    declared with the whole number."""
    if type(direction) is float:
        return int(direction)
    return direction


def _key_pairs(raw_key: Any) -> list[tuple[str, Any]]:
    """The `(field, direction)` pairs of the `key` entry of an index report,
    which comes as pairs or as a mapping."""
    entries = raw_key.items() if isinstance(raw_key, Mapping) else raw_key
    return [
        (field, _whole_direction(direction)) for field, direction in entries
    ]


# pydantic shows only the text of a ValueError, so the advice of the refusal
# of `IndexModelField` is part of the text; the hint stays for code that
# reads `beanie_hint` (the rule of tests/ci: every raise has a hint)
_INDEX_ADVICE = (
    "Pass an IndexModel, or the keys of one, for example [('name', 1)]."
)

# the options that the server leaves out when they are false
_OFF_WHEN_FALSE = ("unique", "sparse", "hidden")

# behavior-changing options that, when present on the server index but omitted
# from the declared index, mean the server index no longer matches
_BEHAVIOR_OPTIONS = (
    *_OFF_WHEN_FALSE,
    "expireAfterSeconds",
    "partialFilterExpression",
    "collation",
    "wildcardProjection",
)


def _server_has_extra_option(
    document: Mapping[str, Any], details: Mapping[str, Any]
) -> bool:
    """Whether the server index carries a behavior-changing option that the
    declared index no longer asks for (for example a removed TTL)."""
    for option in _BEHAVIOR_OPTIONS:
        if option in document:
            continue
        if option in _OFF_WHEN_FALSE:
            if details.get(option):
                return True
        elif details.get(option) is not None:
            return True
    return False


# MongoDB's default collation options when a key is omitted from a declared
# collation; `version` is server-managed and ignored unless declared
_COLLATION_DEFAULTS: dict[str, Any] = {
    "caseLevel": False,
    "caseFirst": "off",
    "strength": 3,
    "numericOrdering": False,
    "alternate": "non-ignorable",
    "maxVariable": "punct",
    "normalization": False,
    "backwards": False,
}


def _option_matches(name: str, server: Any, declared: Any) -> bool:
    """Whether the option `name` as the server holds it is the declared one.
    The server fills a collation with its defaults, so omitted collation keys
    are compared against MongoDB's defaults; it leaves out `unique`, `sparse`
    and `hidden` when they are false."""
    if name == "collation":
        if not isinstance(server, dict):
            return False
        expected = {**_COLLATION_DEFAULTS, **declared}
        return all(server.get(key) == value for key, value in expected.items())
    if name in _OFF_WHEN_FALSE and declared is False:
        return not server
    return bool(server == declared)


def server_index_matches(
    document: Mapping[str, Any], name: str, details: Mapping[str, Any]
) -> bool:
    """The one rule for "the server index `name` is the declared one":
    init_beanie decides by it what to create, and the drift check by it what
    has changed. `document` is the declared index as `IndexModel.document`
    gives it, `details` the entry of the server."""
    if name != document.get("name"):
        return False
    server_key = list(details["key"])
    if all(field != "_fts" for field, _ in server_key):
        if server_key != list(document["key"].items()):
            return False
    if _server_has_extra_option(document, details):
        return False
    return all(
        _option_matches(option, details.get(option), value)
        for option, value in document.items()
        if option not in ("key", "v", "name")
    )


def server_index_blocks(
    document: Mapping[str, Any], name: str, details: Mapping[str, Any]
) -> bool:
    """Whether the server index `name` stops the declared index `document`
    from being created: it has the same name or the same key. An index that
    `server_index_matches` is the declared one and blocks nothing, so the
    caller asks both."""
    if name == document.get("name"):
        return True
    return list(details["key"]) == list(document["key"].items())


class IndexModelField:
    """An index described by a pymongo `IndexModel`: its name, the sorted
    names of its keys and its options. Two descriptions are the same index
    when their keys (names, directions, order) and options are equal."""

    def __init__(self, index: IndexModel):
        document = index.document
        self.index = index
        self.name: str = document["name"]
        self.keys: tuple[tuple[str, Any], ...] = tuple(document["key"].items())
        self.fields: tuple[str, ...] = tuple(sorted(document["key"]))
        self.options: tuple[tuple[str, Any], ...] = tuple(
            sorted(
                (
                    (key, value)
                    for key, value in document.items()
                    if key not in _NOT_OPTIONS
                ),
                key=lambda option: option[0],
            )
        )

    def __eq__(self, other: object) -> bool:
        if isinstance(other, IndexModelField):
            return (self.keys, self.options) == (other.keys, other.options)
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.keys, _freeze(self.options)))

    def __repr__(self) -> str:
        return f"IndexModelField({self.name}, {self.fields}, {self.options})"

    def same_fields(self, other: "IndexModelField") -> bool:
        return self.fields == other.fields

    @staticmethod
    def list_to_index_model(left: list["IndexModelField"]) -> list[IndexModel]:
        return [item.index for item in left]

    @staticmethod
    def merge_indexes(
        left: list["IndexModelField"], right: list["IndexModelField"]
    ) -> list["IndexModelField"]:
        """
        Merge two lists by their whole keys. An index of `right` replaces the
        one of `left` with the same keys or the same name (a name can stand
        for one index only); places are those of the first appearance. A
        difference in more than the name is logged as a warning.
        """
        merged = list(dict.fromkeys(item.keys for item in left))
        by_keys = {item.keys: item for item in left}
        result = [by_keys[keys] for keys in merged]
        for item in right:
            place = next(
                (
                    index
                    for index, earlier in enumerate(result)
                    if earlier.keys == item.keys or earlier.name == item.name
                ),
                None,
            )
            if place is None:
                result.append(item)
                continue
            older = dict(result[place].options)
            newer = dict(item.options)
            older.pop("name", None)
            newer.pop("name", None)
            if older != newer:
                logger.warning(
                    "Index on %s is declared twice with different "
                    "options, %s and %s; the later one is used.",
                    item.fields,
                    older,
                    newer,
                )
            result[place] = item
        return result

    @classmethod
    def from_pymongo_index_information(
        cls, index_info: dict[str, Any]
    ) -> list["IndexModelField"]:
        """Describe the indexes `index_information()` returned, in its order.
        The default index on `_id` is not described."""
        described = []
        for index_name, spec in index_info.items():
            pairs = _key_pairs(spec["key"])
            if pairs == [("_id", 1)]:
                continue
            settings = dict(spec)
            del settings["key"]
            settings.pop("name", None)
            described.append(
                cls(IndexModel(pairs, name=index_name, **settings))
            )
        return described

    @classmethod
    def _validate(cls, value: Any) -> "IndexModelField":
        if isinstance(value, IndexModel):
            return cls(value)
        if isinstance(value, cls):
            raise UsageError(
                f"an index is given as an IndexModel or its keys. {_INDEX_ADVICE}",
                hint=_INDEX_ADVICE,
            )
        try:
            index = IndexModel(value)
        except (TypeError, ValueError) as error:
            raise UsageError(
                f"not an IndexModel or the keys of one: {error}. "
                f"{_INDEX_ADVICE}",
                hint=_INDEX_ADVICE,
            ) from None
        return cls(index)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(cls._validate)
