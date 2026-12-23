"""The trail of a call: the journal entry of a write and the audit event of
every call.

`Trail` holds no state of its own. `DataService` builds one per call from its
current user, actor, journal and audit (a copy made by `for_request`
changes those), so a trail never goes stale. The detail of every
entry and event keeps names and no values, so no value is written anywhere.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, TypeVar

from pydantic import ValidationError
from pymongo.errors import ExecutionTimeout, PyMongoError

from beanie._codec.ejson import to_ejson
from beanie._odm.utils.error_text import (
    DATABASE_FAILED,
    database_error_text,
    scrub_public_text,
)
from beanie._pipeline import reads_of
from beanie.exceptions import (
    AccessError,
    DatabaseMismatchError,
    DatabaseRefusedError,
    HookError,
    JournalError,
    QueryError,
    RevisionChangedError,
    StoredValueError,
)
from beanie.platform.access._audit import AuditEvent, AuditSink
from beanie.platform.access._audited import close_interrupted
from beanie.platform.access._errors import validation_error_text
from beanie.platform.access._journal import Actor, JournalStore
from beanie.platform.access._shape import _VALUE_FREE_DETAIL, _value_free
from beanie.platform.access._writes import _written_count

_T = TypeVar("_T")


class Trail:
    """The journal entry of a write and the audit event of a call."""

    def __init__(
        self,
        *,
        journal: JournalStore | None,
        audit: AuditSink | None,
        user: str | None,
        actor: Actor,
        max_time_ms: int,
    ) -> None:
        self.journal = journal
        self.audit = audit
        self.user = user
        self.actor = actor
        self.max_time_ms = max_time_ms

    def value_free_detail(
        self, collection: str | None, detail: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The detail of a call for the journal and for every audit sink: the
        names and the shape of the request, never the value of a field, so no
        value is written anywhere."""
        found = {
            key: inner
            if key in _VALUE_FREE_DETAIL
            else _value_free(inner, names=key == "pipeline")
            for key, inner in detail.items()
        }
        pipeline = detail.get("pipeline")
        if pipeline is not None:
            # the collections a pipeline joins and writes are names that an
            # audit needs (`$out`, `$merge`, `$lookup`), not values
            try:
                touched = reads_of(pipeline)
            except QueryError:
                touched = None
            if touched is not None and touched.reads:
                found["reads"] = list(touched.reads)
            if touched is not None and touched.writes:
                found["writes"] = list(touched.writes)
        return found

    async def journaled(
        self,
        action: str,
        collection: str,
        ids: Sequence[Any],
        detail: Mapping[str, Any],
        write: Callable[[], Awaitable[_T]],
        counted: Callable[[_T], tuple[int, Sequence[Any] | None]],
        partial: Callable[[Exception], tuple[int, Sequence[Any]] | None]
        | None = None,
        many: bool = False,
    ) -> _T:
        """
        The entry first, the write, the entry closed. Without a journal the
        write is just made. The detail is made value-free here, whatever the caller
        passes, so no value is ever written to the journal.
        """
        if self.journal is None:
            return await write()
        entry = await self.journal.begin(
            action=action,
            collection=collection,
            doc_ids=ids,
            detail=self.value_free_detail(collection, detail),
            user=self.user,
            via=self.actor.via,
            token=self.actor.token,
        )
        try:
            outcome = await write()
        except Exception as problem:
            wrote = partial(problem) if partial is not None else None
            if wrote is not None:
                # the error says what was written before it: say the same
                await self.journal.finish(
                    entry,
                    ok=False,
                    affected=wrote[0],
                    error=type(problem).__name__,
                    doc_ids=wrote[1],
                )
            elif many:
                # a write of many that broke off: nobody knows how far it got
                await self.journal.finish(
                    entry,
                    ok=False,
                    affected=0,
                    error=type(problem).__name__,
                    status="failed_partial_unknown",
                    note="some rows may have changed",
                )
            else:
                await self.journal.finish(
                    entry, ok=False, affected=0, error=type(problem).__name__
                )
            raise
        except BaseException:
            await close_interrupted(self.journal, entry)
            raise
        affected, found = counted(outcome)
        await self.journal.finish(
            entry, ok=True, affected=affected, doc_ids=found
        )
        return outcome

    async def audited(
        self,
        operation: str,
        collection: str | None,
        detail: Mapping[str, Any],
        action: Callable[[], Awaitable[_T]],
        affected: Callable[[_T], int | None] = lambda _: None,
        extra: Callable[[_T], Mapping[str, Any]] | None = None,
    ) -> _T:
        try:
            result = await action()
        except ExecutionTimeout:
            error = AccessError(
                f"the query ran out of time (limit {self.max_time_ms} ms)",
                hint="Add a filter, an index-friendly condition or a "
                "smaller sample.",
            )
            self.record(operation, collection, detail, None, error)
            raise error from None
        except (
            AccessError,
            JournalError,
            QueryError,
            HookError,
            RevisionChangedError,
            StoredValueError,
        ) as error:
            # a refusal, a query that is wrong, or a change that was not made
            # because the edit log could not be written: said as they are
            self.record(operation, collection, detail, None, error)
            raise
        except ValidationError as error:
            # the model refused a document: pydantic's own error goes to the
            # caller; the audit keeps the places and messages of the fields,
            # never the refused values
            self.record(
                operation,
                collection,
                detail,
                None,
                AccessError(
                    validation_error_text(error),
                    hint="Correct the fields named.",
                ),
            )
            raise
        except DatabaseMismatchError as error:
            # a model that was started on another database than the one of
            # the service: a setup mistake, said with the way out
            mismatch = AccessError(
                "the model of the collection was started on another "
                "database than the one of this service",
                hint="Start the models with init_beanie on the database "
                "the service reads.",
            )
            self.record(operation, collection, detail, None, mismatch)
            raise mismatch from error
        except PyMongoError as error:
            # a refusal of a call inside this one is a DatabaseRefusedError
            # already, an AccessError: the branch above has it
            wrapped = DatabaseRefusedError(
                database_error_text(error),
                hint="Look at the log of the database for the details.",
                code=DATABASE_FAILED,
            )
            # The app log and the audit event get the same short text a
            # client gets: the driver text can hold the value of a key or a
            # filter, also of another document.
            logging.getLogger("beanie.platform.access").warning(
                "the database refused %s on %s: %s",
                operation,
                scrub_public_text(str(collection)),
                wrapped.message,
            )
            self.record(
                operation, collection, detail, _written_count(error), wrapped
            )
            raise wrapped from error
        except Exception as error:
            # Anything else is a bug or a malformed request. It is recorded
            # with its type only: the message may hold internals.
            internal = AccessError(
                "the request could not be processed because of an internal "
                f"error ({type(error).__name__})",
                hint="Check the arguments. The failure was recorded in the "
                "audit log.",
            )
            self.record(operation, collection, detail, None, internal)
            raise internal from error
        full = {**detail, **extra(result)} if extra else detail
        self.record(operation, collection, full, affected(result), None)
        return result

    def record(
        self,
        operation: str,
        collection: str | None,
        detail: Mapping[str, Any],
        affected: int | None,
        error: Exception | None,
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.record(
                AuditEvent(
                    operation=operation,
                    collection=(
                        scrub_public_text(collection)
                        if collection is not None
                        else None
                    ),
                    ok=error is None,
                    detail=to_ejson(
                        self.value_free_detail(collection, detail)
                    ),
                    affected=affected,
                    error=scrub_public_text(str(error)) if error else None,
                    user=self.user,
                )
            )
        except Exception:
            # A broken sink must not turn a finished write into an error,
            # but it must not go unnoticed either.
            logging.getLogger("beanie.audit").exception(
                "the audit sink failed to record %s on %s",
                operation,
                scrub_public_text(str(collection)),
            )
