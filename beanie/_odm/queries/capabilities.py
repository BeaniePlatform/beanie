"""What each kind of collection allows. A document class is read and written;
a view is read only. A time series is a document: Beanie refuses nothing on
it, the server decides what it takes and its error is wrapped. The check is
made when a write query is built, so a refusal comes at the call, before any
command is sent and with a text that names the kind (before, an update on a
view stopped on a missing setting and a delete was sent and refused by the
server)."""

from typing import TYPE_CHECKING

from beanie._odm.enums import ModelType
from beanie.exceptions import NotSupportedError

if TYPE_CHECKING:
    from beanie.documents import Document

CAPABILITIES: dict[ModelType, frozenset[str]] = {
    ModelType.Document: frozenset({"read", "write"}),
    ModelType.View: frozenset({"read"}),
}


def allows(model: "type[Document]", capability: str) -> bool:
    """Whether the kind of `model` has `capability` ("read" or "write")."""
    return capability in CAPABILITIES[model.beanie_model.model_type]


def refuse_write(model: "type[Document]", verb: str) -> None:
    """Raise NotSupportedError when `model` is a kind that cannot be written.

    :param verb: the write that was asked, for the text (update, delete,
        replace)
    :raises NotSupportedError: the model is a view
    """
    if not allows(model, "write"):
        raise NotSupportedError(
            f"{model.__name__} is a view, and a view is read only: "
            f"{verb} is not allowed on it",
            hint="Write to the source collection of the view, and read the "
            f"view with {model.__name__}.find().",
        )
