"""
The models of the application in the container notebook.

The container with the default image has no code of the application, so the
notebook has no application models there. A notebook with your models needs an
own image that holds the application code (docs/batteries/
admin-notebook-image.md); the panel sends it the description of the models of
its catalog, and the image compares it with its own.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from beanie._rights import Right
from beanie.documents import Document
from beanie.exceptions import AdminSettingsError
from beanie.notebook._kernel import protocol as p
from beanie.platform.introspection._description import (
    ModelDescriptionError,
    describe_models,
)

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState


def notebook_models(
    state: AdminState,
    *,
    policy: Any = None,
    importable_only: bool = False,
) -> list[type[Document]]:
    """The classes the notebook is built from: every class of the catalog of
    the panel, the children of a family too. The description that goes to an own
    image uses this list.

    When `policy` is given, only collections where the policy grants
    `Right.READ` are included. When `importable_only` is True, classes defined
    in `__main__` (which the notebook subprocess cannot import) are excluded."""
    found: list[type[Document]] = []
    catalog = getattr(state, "models", None)
    views = getattr(catalog, "views", {}) if catalog is not None else {}
    for view in views.values():
        if policy is not None and Right.READ not in policy.rights_of(
            view.collection
        ):
            continue
        for cls in (view.model, *view.classes.values()):
            if importable_only and cls.__module__ == "__main__":
                continue
            if cls not in found:
                found.append(cls)
    return found


def skipped_main_models(
    state: AdminState,
    *,
    policy: Any = None,
) -> list[str]:
    """Names of registered (and policy-readable) models skipped by the
    notebook runner because their `__module__` is `__main__`."""
    skipped: list[str] = []
    catalog = getattr(state, "models", None)
    views = getattr(catalog, "views", {}) if catalog is not None else {}
    for view in views.values():
        if policy is not None and Right.READ not in policy.rights_of(
            view.collection
        ):
            continue
        for cls in (view.model, *view.classes.values()):
            if cls.__module__ == "__main__" and cls.__name__ not in skipped:
                skipped.append(cls.__name__)
    return skipped


def describe_for_image(models: Iterable[type[Document]]) -> str | None:
    """The description an own image compares with its own: tolerant (a custom
    type is recorded by its name), or None when there are no models."""
    found = [m for m in models if isinstance(m, type)]
    if not found:
        return None
    try:
        text = describe_models(found).json
    except ModelDescriptionError as error:
        raise AdminSettingsError(
            str(error),
            hint=error.beanie_hint
            or "Pass only models that describe_models() can describe.",
        ) from error
    if not p.models_fit(text):
        raise AdminSettingsError(
            f"the description of the models is {len(text)} characters, more "
            "than a notebook takes: reduce the models that the admin service "
            "shows",
            hint="Reduce the models that the admin service shows.",
        )
    return text


_IMAGE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def check_image_name(name: str | None) -> None:
    """The name of the image of the notebook is a plain key of the runner (a
    typo in the shape of it is a setting error, not a silent skip of the
    check of the models)."""
    if name is None:
        return
    if not _IMAGE_NAME.fullmatch(name):
        raise AdminSettingsError(
            f"notebook_image {name!r} is not a plain name: use the key of an "
            "image of the runner (letters, digits, - and _), or leave it out "
            "for the default image",
            hint='Use the key of an image of the runner, for example notebook_image="default".',
        )
