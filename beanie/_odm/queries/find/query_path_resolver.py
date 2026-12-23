from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from beanie._odm.fields import FieldRef
from beanie._odm.fields.reference import handle_of
from beanie._odm.utils.field_shapes import class_key

if TYPE_CHECKING:
    from beanie import Document


class QueryPathResolver:
    """Resolves the paths of a query for MongoDB, with the field plan of the
    model.

    A key that is a `FieldRef` gives its stored path. In MongoDB an unfetched
    Link is stored as a **DBRef** whose identifier field is `$id`, not `_id`.
    The plan turns the segment `_id` right after a link field into `$id`,
    for a reference and for a string key alike, unless `fetch_links` is set:
    then the `$lookup` stage already replaces the DBRef with the full
    document, so the path is left as it is.
    """

    def __init__(self, fetch_links: bool) -> None:
        self.fetch_links = fetch_links

    def resolve(
        self, query: Mapping[str, Any], doc: type["Document"]
    ) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for field, value in query.items():
            resolved[self._key(field, doc)] = self._resolve_value(
                field, value, doc
            )
        return resolved

    def _resolve_value(
        self, field: Any, value: Any, doc: type["Document"]
    ) -> Any:
        """The value of a key. Only a filter inside it is walked (the
        clauses of `$and`, `$or`, `$nor`, the filter of `$not` and
        `$elemMatch`); everything else is data and stays as it is."""
        if isinstance(field, str) and field in ("$and", "$or", "$nor"):
            if isinstance(value, list | tuple):
                return [self._clause(item, doc) for item in value]
            return value
        if isinstance(field, str) and field in ("$not", "$elemMatch"):
            return self._clause(value, doc)
        if (
            isinstance(field, str)
            and not field.startswith("$")
            and isinstance(value, Mapping)
        ):
            return {
                name: self._clause(inner, doc)
                if name in ("$not", "$elemMatch")
                else inner
                for name, inner in value.items()
            }
        return value

    def _clause(self, clause: Any, doc: type["Document"]) -> Any:
        return (
            self.resolve(clause, doc)
            if isinstance(clause, Mapping)
            else clause
        )

    def _key(self, field: Any, doc: type["Document"]) -> Any:
        """The stored text of a key of the query: a reference as its stored
        path, a string as written, with the `_id` of a link as `$id`."""
        if not isinstance(field, (str, FieldRef)):
            return field
        text = str(field)
        handle = handle_of(doc)
        if handle is None or self.fetch_links or "_id" not in text:
            return text if isinstance(field, FieldRef) else field
        return handle.plan.resolve_key(class_key(doc), text, self.fetch_links)
