from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import Any

from beanie.documents import Document
from beanie.exceptions import MigrationDefinitionError


def function_name(function: Callable[..., Any]) -> str:
    return getattr(function, "__name__", repr(function))


def validated_document_models(
    document_models: Sequence[type[Document]],
) -> list[type[Document]]:
    if isinstance(document_models, str | bytes) or not isinstance(
        document_models, Sequence
    ):
        raise MigrationDefinitionError(
            "document_models must be a list of Document classes, "
            f"got {document_models!r}",
            hint="Pass a list of Document classes, for example document_models=[Note] or document_models=[].",
        )
    models = list(document_models)
    for item in models:
        if not (isinstance(item, type) and issubclass(item, Document)):
            raise MigrationDefinitionError(
                "every item in document_models must be a Document class, "
                f"got {item!r}",
                hint="Pass Document subclasses in document_models, for example document_models=[OldNote, Note].",
            )
    return models


class BaseMigrationController(ABC):
    def __init__(self, function: Callable[..., Any]) -> None:
        self.function = function

    @abstractmethod
    async def run(self, session):
        pass

    @property
    @abstractmethod
    def models(self) -> list[type[Document]]:
        pass
