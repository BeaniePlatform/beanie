"""
A change written to the edit log around a write: the entry first, the write,
then the entry closed. Every page of the panel and every command of the account tools that
changes data goes through `audited`, so the order is kept in one place:

- if the entry cannot be written, the write does not happen and
  `JournalError` is raised;
- if the write fails, the entry is closed as failed and the error is raised
  again for the page to show;
- if it works, the entry is closed with the number of documents it changed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, TypeVar

from pydantic import ValidationError
from pymongo.errors import PyMongoError

from beanie._odm.utils.error_text import database_error_text, public_text
from beanie.exceptions import AccessError
from beanie.platform.access._errors import validation_error_text
from beanie.platform.access._journal import JournalStore

T = TypeVar("T")


async def close_interrupted(journal: JournalStore, entry: Any) -> None:
    """Close the entry of a call that was stopped (a cancelled task, a closed
    connection, a server that ends): the change may or may not have been
    made. The one place for every path that writes an entry around a write."""
    await journal.finish(
        entry,
        ok=False,
        affected=0,
        status="interrupted",
        note="the call was stopped, the change may have been made",
    )


def describe_error(error: Exception) -> str:
    """What went wrong, with the hint if there is one, safe to show."""
    if isinstance(error, PyMongoError):
        return database_error_text(error)
    if isinstance(error, ValidationError):
        return validation_error_text(error)
    return public_text(error)


async def audited(
    journal: JournalStore | None,
    *,
    user: str | None,
    action: str,
    collection: str,
    doc_ids: Sequence[Any],
    detail: Mapping[str, Any],
    write: Callable[[], Awaitable[T]],
    affected: Callable[[T], int | None],
    catch: tuple[type[Exception], ...] = (AccessError, PyMongoError),
    describe: Callable[[Exception], str] = describe_error,
    via: str = "panel",
    token: str | None = None,
    security: bool = False,
) -> T:
    """
    Log, write, close. `affected` reads the number of documents the write
    changed from its result, so the entry never says 0 for a change that was
    made. `catch` are the errors that close the entry as failed
    (and are raised again); anything else is a bug and leaves the entry open,
    which the log shows as pending. `describe` is the text kept in the entry.
    `security` marks a decision about people or rights: it never expires.
    """
    if journal is None:
        # the history is switched off in the config: the change is made
        # without an entry
        return await write()
    entry = await journal.begin(
        user=user,
        action=action,
        collection=collection,
        doc_ids=doc_ids,
        detail=detail,
        via=via,
        token=token,
        security=security,
    )
    try:
        outcome = await write()
    except catch as problem:
        await journal.finish(
            entry, ok=False, affected=0, error=describe(problem)
        )
        raise
    except Exception:
        # a bug: the entry stays open, which the log shows as pending
        raise
    except BaseException:
        await close_interrupted(journal, entry)
        raise
    await journal.finish(entry, ok=True, affected=affected(outcome))
    return outcome
