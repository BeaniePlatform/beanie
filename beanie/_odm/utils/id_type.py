"""The type of the `_id` of a model, read from the model. A caller that holds a
text for an id (a GraphQL key, a path parameter) asks here what the model says
the id is; nothing guesses that a text of 24 hex digits is an ObjectId when the
model says `str`."""

from typing import TYPE_CHECKING, Any

from beanie._codec.ids import IdCodec
from beanie._odm.utils.typing import extract_id_class

if TYPE_CHECKING:
    from beanie.documents import Document


def id_type_of(model: type["Document"]) -> type[Any] | None:
    """The type of the id of a document class, without the `| None`."""
    fields = getattr(model, "model_fields", None)
    if not fields or "id" not in fields:
        return None  # not a document class: the type is not known
    return extract_id_class(fields["id"].annotation)


def id_from_text(model: type["Document"], key: Any) -> Any:
    """`key` as the id of `model`: a text becomes an ObjectId only when the
    model's id is an ObjectId and the text is one; any other key is returned
    as it is."""
    id_class = id_type_of(model)
    if id_class is None:
        return key
    return IdCodec(id_class).read_text(key)
