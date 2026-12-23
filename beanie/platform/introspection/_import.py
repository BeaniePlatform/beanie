"""
Import the modules that hold the real models of an application.

Both the worker of an own image and the tools for its build take the Beanie
documents from modules named by dotted names. The names are checked as names
(no path, no space, no operator) before anything is imported.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

from beanie.documents import Document, View
from beanie.exceptions import ModelImportError

MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
MAX_NAME = 200


def module_names(text: str, source: str = "the module list") -> list[str]:
    """The dotted names in `text`, separated by commas, each checked."""
    names = [part.strip() for part in text.split(",")]
    for name in names:
        if len(name) > MAX_NAME or not MODULE_NAME.fullmatch(name):
            raise ModelImportError(
                f"{source} names {name!r}, which is not the name of a "
                "module: give dotted names, separated by commas",
                hint="Give dotted module names, separated by commas, for example `app.models,app.users`.",
            )
    return names


def import_documents(
    names: list[str], source: str = "the module list"
) -> dict[str, Any]:
    """The Beanie documents of the modules, by class name. Only the classes
    found there, never beanie's own."""
    found: dict[str, Any] = {}
    for name in names:
        try:
            module = importlib.import_module(name)
        except (Exception, SystemExit) as error:
            raise ModelImportError(
                f"{source}: the image could not import {name!r} "
                f"({type(error).__name__}): the models of the application "
                "must import with no network and no secret",
                hint="Make the module import with no network and no secret: read settings inside a function, not at import time.",
            ) from error
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, (Document, View))
                and not value.__module__.startswith("beanie.")
            ):
                known = found.get(value.__name__)
                if known is not None and known is not value:
                    raise ModelImportError(
                        f"{source}: two different classes are called "
                        f"{value.__name__!r} ({known.__module__} and "
                        f"{value.__module__}): the models are told apart "
                        "by name, so each name must be one class",
                        hint="Rename one of the two classes so that each class name is used once.",
                    )
                found[value.__name__] = value
    return found
