"""
Documents the person ticked on the collection page: how the ids that come
back in an address become a filter, for export and for deletion.
"""

from __future__ import annotations

from typing import Any

from beanie.exceptions import FilterError
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import coerce
from beanie.platform.introspection._ir import FieldSchema

MAX_PICKED = 100


def picked_filter(
    service: DataService, collection: str, texts: list[str]
) -> dict[str, Any]:
    """
    A filter for the ticked ids. It raises `FilterError` when there are too
    many or one of them cannot be read as an id of this collection.
    """
    if len(texts) > MAX_PICKED:
        raise FilterError(
            f"At most {MAX_PICKED} documents can be picked at a time.",
            hint="Pick fewer documents, or act on them in several steps.",
        )
    kind = FieldSchema("_id", service.id_type(collection))
    return {
        "_id": {
            "$in": [coerce(text, kind, document_id=True) for text in texts]
        }
    }
