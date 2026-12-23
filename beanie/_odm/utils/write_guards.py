"""Checks that run before the hooks of a write.

A method of a document that is wrapped with one of these decorators looks at
the document first, before validation and before any hook, so a call that
cannot work stops at once and no hook has run for it.
"""

import functools
from typing import TYPE_CHECKING, TypeVar, cast

from typing_extensions import ParamSpec

from beanie._odm.lifecycle import Lifecycle, marks_of
from beanie._odm.utils.error_context import with_place
from beanie.exceptions import DocumentNotSavedError

if TYPE_CHECKING:
    from beanie.documents import AsyncDocMethod, Document

P = ParamSpec("P")
R = TypeVar("R")


def refuse_unsaved(
    f: "AsyncDocMethod[P, R]",
) -> "AsyncDocMethod[P, R]":
    @functools.wraps(f)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        document = cast("Document", args[0])
        marks = marks_of(document)
        if document.id is None or (
            marks.lifecycle is Lifecycle.NEW and marks.client_id
        ):
            action = "restore" if f.__name__ == "restore" else "remove"
            raise with_place(
                DocumentNotSavedError(
                    f"cannot {action} unsaved {type(document).__name__} via {f.__name__}()",
                    hint="Call insert() or save() first before calling "
                    f"{f.__name__}().",
                ),
                model=type(document),
                document_id=document.id,
            )
        return await f(*args, **kwargs)

    return wrapper
