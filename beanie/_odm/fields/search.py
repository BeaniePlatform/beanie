from collections.abc import Mapping
from typing import Any, ClassVar

from pydantic import BaseModel, Field, model_validator

from beanie._odm.fields.score_markers import SEARCH_SCORE
from beanie.exceptions import SearchDefinitionError


def _refuse_no_mapping(dynamic: object, fields: object) -> None:
    """A search index maps something: `dynamic=True` or at least one field."""
    if not dynamic and not fields:
        raise SearchDefinitionError(
            "SearchIndex needs dynamic=True or at least one entry in fields",
            hint="Set dynamic=True or list at least one field in fields.",
        )


class SearchIndex(BaseModel):
    """
    Atlas Search (full-text) index definition, assigned to a Document's
    ``Settings.search_indexes``. Requires Atlas Search (MongoDB Atlas, or
    mongodb-atlas-local for development).

    ```python
    class Article(Document):
        title: str

        class Settings:
            search_indexes = [
                SearchIndex(name="default", fields={"title": {"type": "string"}})
            ]
    ```
    """

    index_type: ClassVar[str] = "search"

    name: str = "default"
    dynamic: bool = False
    fields: dict[str, Any] = Field(default_factory=dict)
    analyzer: str | None = None
    search_analyzer: str | None = None

    def __init__(self, **data: Any) -> None:
        # the call refuses first, so the caller gets the Beanie error and its
        # hint; the validator below is the same rule for the model that
        # pydantic builds from a dict (`model_validate`), where pydantic
        # wraps the error in its own
        _refuse_no_mapping(data.get("dynamic", False), data.get("fields"))
        super().__init__(**data)

    @model_validator(mode="after")
    def _needs_mappings(self) -> "SearchIndex":
        _refuse_no_mapping(self.dynamic, self.fields)
        return self

    def matches(self, server_definition: Mapping[str, Any]) -> bool:
        """
        Whether an index's `latestDefinition` as reported by Atlas is the
        definition declared here. Atlas expands field mappings with their
        defaults (a declared `{"type": "string"}` comes back with
        `indexOptions`, `store`, `norms`...), so exact equality would report
        a conflict for every static mapping: everything declared must match,
        extra keys inside a field mapping are tolerated, but the set of
        mapped fields must be identical so an added or removed field is
        still detected. A field with several types is a list of mappings,
        compared element by element.
        """
        return _contains(self.build_definition(), server_definition)

    def build_definition(self) -> dict[str, Any]:
        # "fields" is always present: Atlas reports it back as {} for a
        # dynamic-only index, and the lifecycle compares definitions.
        definition: dict[str, Any] = {
            "mappings": {"dynamic": self.dynamic, "fields": self.fields}
        }
        if self.analyzer is not None:
            definition["analyzer"] = self.analyzer
        if self.search_analyzer is not None:
            definition["searchAnalyzer"] = self.search_analyzer
        return definition


# the kinds of a field mapping that hold a `fields` mapping of their own
_NESTED_TYPES = ("document", "embeddedDocuments")


def _contains(declared: Any, actual: Any, where: str = "root") -> bool:
    """
    Whether what Atlas reports holds everything that is declared. Extra
    keys inside a field mapping are tolerated (Atlas adds defaults), a list
    (a field with several types) is compared element by element, and the
    names of the fields must be the same on both sides: a mapping that is a
    set of field names (`mappings.fields`, and `fields` of a document or
    embeddedDocuments mapping) has exact keys. `where` says what the
    mapping is: "root" (the definition), "mappings", "names" (field names),
    "field" (one field mapping) or "other".
    """
    if isinstance(declared, list):
        return (
            isinstance(actual, list)
            and len(declared) == len(actual)
            and all(
                _contains(d, a, where)
                for d, a in zip(declared, actual, strict=True)
            )
        )
    if isinstance(declared, Mapping):
        if not isinstance(actual, Mapping):
            return False
        if where == "names" and declared.keys() != actual.keys():
            return False
        return all(
            key in actual
            and _contains(value, actual[key], _inside(where, key, declared))
            for key, value in declared.items()
        )
    return bool(declared == actual)


def _inside(where: str, key: str, mapping: Mapping[str, Any]) -> str:
    """What the value under `key` of a mapping that is `where` is."""
    if where == "root":
        return "mappings" if key == "mappings" else "other"
    if where == "names":
        return "field"
    if key == "fields" and (
        where == "mappings" or mapping.get("type") in _NESTED_TYPES
    ):
        return "names"
    return "other"


def SearchScore(default: float = 0.0) -> Any:
    """
    Sentinel default for a projection-model field that should be populated
    with Atlas's ``{"$meta": "searchScore"}`` value after a `.search()`
    call, e.g.:

    ```python
    class ArticleResult(Article):
        score: float = SearchScore()
    ```
    """
    return Field(default=default, json_schema_extra={SEARCH_SCORE: True})
