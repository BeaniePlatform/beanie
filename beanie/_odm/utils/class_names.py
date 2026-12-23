"""The one check that no two models of a server or panel share a class name:
the assistant, the pages and `describe` name a model by its class name."""

from __future__ import annotations

from collections.abc import Iterable

from beanie.documents import Document
from beanie.exceptions import ModelAdminError


def refuse_same_class_names(models: Iterable[type[Document]]) -> None:
    """Raise `ModelAdminError` when two of `models` have one class name; the
    text names the module and the class of both."""
    seen: dict[str, type[Document]] = {}
    for model in models:
        other = seen.setdefault(model.__name__, model)
        if other is not model:
            raise ModelAdminError(
                f"two models are called {model.__name__}: "
                f"{other.__module__}.{other.__qualname__} and "
                f"{model.__module__}.{model.__qualname__}",
                hint="Give the classes different names.",
            )
