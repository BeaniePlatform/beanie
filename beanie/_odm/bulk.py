import asyncio
import copy
import json
from collections.abc import (
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Any, NoReturn, Self, TypeAlias, overload

from bson.binary import Binary
from pymongo import (
    DeleteMany,
    DeleteOne,
    InsertOne,
    ReadPreference,
    UpdateMany,
    UpdateOne,
)
from pymongo import (
    ReplaceOne as DriverReplaceOne,
)
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import (
    BulkWriteError,
    ClientBulkWriteException,
    PyMongoError,
)
from pymongo.results import (
    BulkWriteResult,
    ClientBulkWriteResult,
    DeleteResult,
    InsertManyResult,
    UpdateResult,
)

from beanie._odm import binding
from beanie._odm.cache import invalidates
from beanie._odm.database_context import (
    check_known_database,
    current_database,
    database_to_remember,
    default_database,
    is_same_db,
)
from beanie._odm.lifecycle import Lifecycle, marks_of, restore_lifecycle
from beanie._odm.revision import revision_key_of
from beanie._odm.utils.driver_errors import (
    key_pattern_in,
    short_text,
    with_text,
    wrapped_class,
)
from beanie._odm.utils.driver_options import wrapping_unknown_options
from beanie._odm.utils.sensitive_namespaces import hide_values
from beanie.exceptions import (
    DatabaseMismatchError,
    NotSupportedError,
    RevisionConflictError,
)

if TYPE_CHECKING:
    from beanie import Document
    from beanie._odm.actions import AfterWrite

_WriteOperation: TypeAlias = (
    DeleteMany
    | DeleteOne
    | InsertOne[Mapping[Any, Any]]
    | DriverReplaceOne[Mapping[Any, Any]]
    | UpdateMany
    | UpdateOne
)

# The client bulk write (one request for operations of several collections)
# is a feature of MongoDB 8.0 and newer.
_CLIENT_BULK_WRITE_FROM = 8


@dataclass
class _Entry:
    """One queued operation and the collection it is for."""

    collection: str
    object_class: "type[Document]"
    operation: _WriteOperation
    # what follows the write of a document, once the database has applied
    # the operation (baseline, files, revision id, after hooks); none for an
    # operation that has no such work
    after: "AfterWrite | None" = None
    # the free driver arguments of the write and the call they were given to
    # ("update()"), so that a value the driver refuses when the queue is sent
    # is told as the error of that argument
    call: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)
    prior_lifecycle: Lifecycle | None = None
    cascade_key: tuple[Any, ...] | None = None


def _cascade_payload(entry: _Entry) -> Any:
    """The document fields (excluding `_id` and any generated revision key)
    a cascaded operation writes, so an unchanged repeat can be told apart
    from a later edit. The filter for a delete and for the insert of an
    absent document, whose repeats change nothing."""
    operation = entry.operation
    if isinstance(operation, (InsertOne, DriverReplaceOne)):
        ignored = {"_id"}
        if entry.object_class.beanie_model.settings.use_revision:
            ignored.add(revision_key_of(entry.object_class))
        return {k: v for k, v in operation._doc.items() if k not in ignored}
    return operation._filter


def _discard_entries(entries: list[_Entry]) -> None:
    """Restore the prior lifecycle of every queued document and empty the
    queue."""
    for entry in reversed(entries):
        if entry.after is not None and entry.prior_lifecycle is not None:
            restore_lifecycle(entry.after.owner, entry.prior_lifecycle)
    entries.clear()


class QueuedOperations(Sequence[_WriteOperation]):
    """A live view of the queue of a writer: the operations of all its
    collections in the order they are sent."""

    def __init__(self, entries: list[Any]) -> None:
        self._entries: list[_Entry] = entries

    def _all(self) -> list[_WriteOperation]:
        return [entry.operation for entry in self._entries]

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[_WriteOperation]:
        return iter(self._all())

    @overload
    def __getitem__(self, index: int) -> _WriteOperation: ...

    @overload
    def __getitem__(self, index: slice) -> list[_WriteOperation]: ...

    def __getitem__(
        self, index: int | slice
    ) -> _WriteOperation | list[_WriteOperation]:
        return self._all()[index]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (list, QueuedOperations)):
            return self._all() == list(other)
        return NotImplemented

    def clear(self) -> None:
        """Empty the whole queue and restore discarded documents' prior
        lifecycle."""
        _discard_entries(self._entries)


_RAW_COUNTS = ("nInserted", "nUpserted", "nMatched", "nModified", "nRemoved")

_COUNT_NAMES = (
    "inserted_count",
    "matched_count",
    "modified_count",
    "deleted_count",
    "upserted_count",
)


@dataclass(kw_only=True)
class WriterResult:
    """The result of a write, one type for all of them: `insert_many()`, the
    `update()`,
    `delete()` and `replace_one()` of a query, `update_all()`, `delete_all()`, the `delete()` of a document
    and `BulkWriter.commit()`. The names are the names of the pymongo
    results; what has no sense for the write is `None` (`modified_count` of a
    delete, `inserted_ids` of an update). A write that the server did not
    acknowledge (`w=0`) has `acknowledged=False` and no counts, and does not
    raise. A write that a `BulkWriter` queued gives `None`, the result comes
    from `commit()`.

    Any other attribute of the result of the driver is read through `raw`,
    the driver result itself (`result.raw.bulk_api_result`); `raw_result` is
    its dictionary of the answer of the server, as before.

    The counts of `commit()` are numbers (0 when the write was not
    acknowledged); `batches`, `client_result` and `by_collection` belong to
    it too.

    :param raw: the result of the driver: `InsertManyResult`,
        `UpdateResult` or `DeleteResult`; None for `commit()`.
    :param inserted_ids: the ids of an `insert_many()`, in the order of the
        list.
    :param upserted_id: the id of the row that an update or a replace
        inserted, else None.
    :param batches: the driver results per batch in the order of sending,
        on MongoDB 6.0 and 7.0 (and for one collection); empty when the
        client bulk write was used.
    :param client_result: the driver result of the client bulk write
        (several collections on MongoDB 8.0 and newer), else None.
    :param by_collection: the counts per collection name.
    :param upserted_ids: the id of every upserted row by the place of its
        operation in the queue.
    """

    inserted_count: int | None = 0
    matched_count: int | None = 0
    modified_count: int | None = 0
    deleted_count: int | None = 0
    upserted_count: int | None = 0
    acknowledged: bool = True
    upserted_ids: dict[int, Any] = field(default_factory=dict)
    batches: list[BulkWriteResult] = field(default_factory=list)
    client_result: ClientBulkWriteResult | None = None
    by_collection: dict[str, dict[str, int]] = field(default_factory=dict)
    inserted_ids: list[Any] | None = None
    upserted_id: Any = None
    raw: Any = None

    @property
    def raw_result(self) -> Any:
        """The dictionary of the answer of the server, from the driver
        result (None when there is none, as for `commit()`)."""
        return getattr(self.raw, "raw_result", None)

    @classmethod
    def from_insert_many(cls, raw: InsertManyResult) -> "WriterResult":
        """The result of `insert_many()` from the driver result."""
        acknowledged = raw.acknowledged
        return cls(
            acknowledged=acknowledged,
            inserted_count=len(raw.inserted_ids) if acknowledged else None,
            matched_count=None,
            modified_count=None,
            deleted_count=None,
            upserted_count=None,
            inserted_ids=list(raw.inserted_ids),
            raw=raw,
        )

    @classmethod
    def from_update(cls, raw: UpdateResult) -> "WriterResult":
        """The result of an update or a replace from the driver result."""
        acknowledged = raw.acknowledged
        return cls(
            acknowledged=acknowledged,
            inserted_count=None,
            matched_count=raw.matched_count if acknowledged else None,
            modified_count=raw.modified_count if acknowledged else None,
            deleted_count=None,
            upserted_count=(
                int(raw.upserted_id is not None) if acknowledged else None
            ),
            upserted_id=raw.upserted_id if acknowledged else None,
            raw=raw,
        )

    @classmethod
    def from_delete(cls, raw: DeleteResult) -> "WriterResult":
        """The result of a delete from the driver result."""
        acknowledged = raw.acknowledged
        return cls(
            acknowledged=acknowledged,
            inserted_count=None,
            matched_count=None,
            modified_count=None,
            deleted_count=raw.deleted_count if acknowledged else None,
            upserted_count=None,
            raw=raw,
        )

    def _add(
        self,
        collection: str,
        *,
        inserted_count: int = 0,
        matched_count: int = 0,
        modified_count: int = 0,
        deleted_count: int = 0,
        upserted_count: int = 0,
    ) -> None:
        sums = self.by_collection.setdefault(
            collection, dict.fromkeys(_COUNT_NAMES, 0)
        )
        sums["inserted_count"] += inserted_count
        sums["matched_count"] += matched_count
        sums["modified_count"] += modified_count
        sums["deleted_count"] += deleted_count
        sums["upserted_count"] += upserted_count
        self.inserted_count = (self.inserted_count or 0) + inserted_count
        self.matched_count = (self.matched_count or 0) + matched_count
        self.modified_count = (self.modified_count or 0) + modified_count
        self.deleted_count = (self.deleted_count or 0) + deleted_count
        self.upserted_count = (self.upserted_count or 0) + upserted_count


@dataclass
class _Outcome:
    """Which collections a failed commit left applied, partly applied and
    not applied."""

    applied: list[str] = field(default_factory=list)
    partly: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    # the operations that were applied, in the order they were queued
    entries: list[_Entry] = field(default_factory=list)
    # how many operations of each partly applied collection were applied
    counts: dict[str, int] = field(default_factory=dict)
    # the collections that had a failed operation
    failed: list[str] = field(default_factory=list)
    # the answer of the driver, as far as the way of sending has one
    driver_result: Any = None

    def attach_to(self, error: Any) -> None:
        """Attach the four outcome attributes to the error of a failed
        commit."""
        error.applied_collections = list(self.applied)
        error.partial_collections = dict(self.counts)
        error.failed_collections = list(self.failed)
        error.driver_result = self.driver_result

    def describe(self, rolled_back: bool) -> str:
        def names(found: list[str]) -> str:
            return ", ".join(found) or "none"

        text = (
            f"Applied collections: {names(self.applied)}. "
            f"Partly applied: {names(self.partly)}. "
            f"Not applied: {names(self.waiting)}."
        )
        if rolled_back:
            text += (
                " The write ran in a transaction: nothing is applied and "
                "the queue is kept."
            )
        return text


class BulkWriter:
    """
    Queues MongoDB write operations (insert/update/delete/replace) and
    sends them together with `commit()` instead of one round-trip per
    operation. Usable directly, or as an async context manager that
    commits automatically on a clean exit - and *not* on an exception, so
    a queue left half-built when something goes wrong partway through
    never gets sent.

    The operations may be for several collections of one database. They
    are sent in the order of the calls. On MongoDB 8.0 and newer a writer
    with several collections sends all of it in one request (the client
    bulk write of the driver). On 6.0 and 7.0 consecutive operations of
    one collection go as one batch and a change of the collection starts a
    new batch, one request per batch.

    `commit()` means "send the batch", it is not the commit of a
    transaction. Without a transaction nothing is rolled back when the
    sending fails in the middle: what the server applied stays applied.
    Only a transaction gives all or nothing: give the writer the session
    of a started transaction, `BulkWriter(session=session)`.

    :param session: pymongo session to run the writes under. The session
        belongs to the writer; a call that queues an operation does not
        take one.
    :param ordered: MongoDB executes an ordered bulk write serially,
        stopping at the first failure; an unordered one may run
        operations in any order and keeps going past individual
        failures. Defaults to ordered.
    :param object_class: the `Document` class the writer is for.
        It fixes the database of the writer; it is normally left unset
        and taken from the first queued operation.
    :param bypass_document_validation: skip MongoDB's own
        schema-validation rules for every operation in the batch.
    :param comment: attached to the bulk write command as-is, for
        server-side logging/auditing.
    """

    def __init__(
        self,
        *,
        session: AsyncClientSession | None = None,
        ordered: bool = True,
        object_class: type["Document"] | None = None,
        bypass_document_validation: bool | None = False,
        comment: Any | None = None,
    ) -> None:
        self.session = session
        self.ordered = ordered
        self.bypass_document_validation = bypass_document_validation
        self.comment = comment
        self.object_class = object_class
        active = current_database()
        self._from_block = active is not None
        self._database: AsyncDatabase | None = (
            database_to_remember(object_class)
            if object_class is not None
            else active
        )
        self._entries: list[_Entry] = []
        self._sending_count: int = 0
        self._sending: asyncio.Lock = asyncio.Lock()

    @property
    def operations(self) -> QueuedOperations:
        """The operations that wait for `commit()`, of all collections, in
        the order they are sent. It reads like a list (`len`, iteration,
        indexing) and `clear()` empties the whole queue."""
        return QueuedOperations(self._entries)

    def _cascade_record(
        self,
        identity: tuple[Any, ...],
        action: Any,
        start: int,
        *,
        covered_by: tuple[Any, ...] = (),
    ) -> None:
        """Tag the cascaded entry queued at `start` with `(identity, action)`.
        If the most recent waiting cascade entry for `identity` is the same
        action with the same payload, drop the duplicate so two owners sharing
        an unchanged linked document still queue it once. A new entry is a
        duplicate too when that entry has an action in `covered_by`, whatever
        it holds."""
        key = (identity, action)
        new_entry = self._entries[start]
        previous = next(
            (
                entry
                for entry in reversed(self._entries[:start])
                if entry.cascade_key is not None
                and entry.cascade_key[0] == identity
            ),
            None,
        )
        if (
            previous is not None
            and previous.cascade_key is not None
            and (
                previous.cascade_key[1] in covered_by
                or (
                    previous.cascade_key == key
                    and _cascade_payload(previous)
                    == _cascade_payload(new_entry)
                )
            )
        ):
            _discard_entries(self._entries[start:])
            del self._entries[start:]
            return
        new_entry.cascade_key = key

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            _discard_entries(self._entries)
            return
        await self.commit()

    def _add_operation(
        self,
        object_class: type["Document"],
        operation: _WriteOperation,
        *,
        session: AsyncClientSession | None = None,
        after: "AfterWrite | None" = None,
        database: AsyncDatabase | None = None,
        call: str = "",
        options: Mapping[str, Any] | None = None,
    ) -> None:
        from beanie._encryption._rows import refuse_queryable_bulk

        refuse_queryable_bulk(object_class)
        if session is not None:
            raise NotSupportedError(
                "a session cannot be given together with bulk_writer: give it "
                "to the writer instead, BulkWriter(session=session)",
                hint="Give the session to the writer: BulkWriter(session=session).",
            )
        resolved = self._check_database(object_class, database)
        self._database = resolved
        prior_lifecycle: Lifecycle | None = None
        if after is not None:
            prior_lifecycle = marks_of(after.owner).lifecycle
            after.hand_over()
        if self.object_class is None:
            self.object_class = object_class
        self._entries.append(
            _Entry(
                collection=_collection_name(object_class),
                object_class=object_class,
                operation=operation,
                after=after,
                call=call,
                options=dict(options) if options else {},
                prior_lifecycle=prior_lifecycle,
            )
        )

    def _check_database(
        self,
        object_class: type["Document"],
        database: AsyncDatabase | None,
    ) -> AsyncDatabase | None:
        """Decision of Roman, odm-10: a class has no database of its own. An
        operation is refused when its query or loaded document remembers
        another database than the writer, or when the database of the writer
        is not one the class was prepared for. Gives the database the writer
        belongs to after this operation; nothing is changed here."""
        writer_database = self._database
        if writer_database is None:
            writer_database = default_database(object_class)
        if (
            database is not None
            and writer_database is not None
            and not is_same_db(database, writer_database)
        ):
            raise DatabaseMismatchError(
                f"this operation of {object_class.__name__} belongs to "
                f"database '{database.name}', but the BulkWriter belongs to "
                f"'{writer_database.name}'. A writer takes the database it "
                "was made in; make one writer for each database.",
                hint="Make one BulkWriter for each database.",
            )
        if writer_database is not None:
            check_known_database(object_class, writer_database)
        return writer_database

    async def commit(self) -> WriterResult:
        """
        Send the queued operations, then empty the queue. The result is
        always one `WriterResult`, the same for every way of sending; with
        nothing queued it is empty (all counts 0). A second `commit()` on
        the same writer waits for the first one and then sends what is
        left (usually nothing, so an empty result).

        When the sending fails in the middle, what the server applied stays
        applied (unless a transaction is rolled back) and the writer drops
        it from the queue: the batches that were applied completely, and
        inside the failing batch the operations the server reported as
        applied. The failed operations and the ones not sent stay, so a
        repeated `commit()` continues from the place of the failure. The
        error is the wrapped driver error of the bulk write, and its text
        names the collections that were applied, partly applied and not
        applied.

        A write of a document that was queued on the writer is finished here:
        for each operation that the database applied, once and in the order
        of the queue, the document counts as saved, its files are flushed or
        released, its new revision id is set and its after actions run. An
        operation that was not applied gets none of it until a later commit
        applies it. An error of an after action is raised by `commit()` once
        the work of the other operations is done.
        """
        async with self._sending:
            if not self._entries:
                return WriterResult()
            self._sending_count = len(self._entries)
            if self._can_send_in_one_request():
                return await self._send_in_one_request()
            return await self._send_batch_by_batch()

    def _can_send_in_one_request(self) -> bool:
        """The client bulk write needs MongoDB 8.0 or newer (the driver
        that beanie requires has it), and does not take an unacknowledged
        write concern."""
        newest = max(
            binding.client_major_version(
                self._collection_of(entry).database.client,
                binding.database_major_version(entry.object_class),
            )
            for entry in self._entries
        )
        if newest < _CLIENT_BULK_WRITE_FROM:
            return False
        # the write concern that applies to a collection is its own, else
        # the one of its database, else the one of the client: one request
        # has one write concern, so every collection must have the same one
        concerns = {
            json.dumps(collection.write_concern.document, sort_keys=True)
            for collection in self._touched_collections().values()
        }
        return len(concerns) == 1 and all(
            collection.write_concern.acknowledged
            for collection in self._touched_collections().values()
        )

    def _touched_collections(self) -> dict[str, AsyncCollection[Any]]:
        """The collections of the queued operations by name."""
        touched: dict[str, AsyncCollection[Any]] = {}
        for entry in self._entries:
            if entry.collection not in touched:
                touched[entry.collection] = self._collection_of(entry)
        return touched

    def _in_transaction(self) -> bool:
        return self.session is not None and self.session.in_transaction

    def _collection_of(self, entry: _Entry) -> AsyncCollection[Any]:
        if self._database is not None and entry.collection:
            return self._database[entry.collection]
        return entry.object_class.get_pymongo_collection()

    def _batches(self) -> list[tuple[int, int]]:
        """The (start, end) places in the queue of the batches: consecutive
        operations of one collection."""
        batches: list[tuple[int, int]] = []
        start = 0
        for place in range(1, len(self._entries) + 1):
            if (
                place == len(self._entries)
                or self._entries[place].collection
                != self._entries[start].collection
            ):
                batches.append((start, place))
                start = place
        return batches

    @staticmethod
    def _driver_arguments(
        entries: Sequence[_Entry],
    ) -> AbstractContextManager[None]:
        """The context of a send of `entries`: a driver argument that the
        driver refuses (a name it does not take, a value it refuses) comes out
        as the `QueryError` with a hint that the same write gives when it runs
        at once."""
        named = [entry for entry in entries if entry.options]
        return wrapping_unknown_options(
            ", ".join(dict.fromkeys(entry.call for entry in named)),
            {
                name: value
                for entry in named
                for name, value in entry.options.items()
            },
        )

    async def _send_batch_by_batch(self) -> WriterResult:
        in_transaction = self._in_transaction()
        result = WriterResult()
        applied: list[int] = []
        failed: list[BulkWriteError] = []
        batch_parts: list[tuple[int, int, BulkWriteResult]] = []
        for start, end in self._batches():
            entries = self._entries[start:end]
            collection = self._collection_of(entries[0])
            # a write that stopped half way may have changed rows too
            async with invalidates(
                (collection.name, collection.database.name)
            ):
                try:
                    with self._driver_arguments(entries):
                        part = await collection.bulk_write(
                            [entry.operation for entry in entries],
                            ordered=self.ordered,
                            bypass_document_validation=bool(
                                self.bypass_document_validation
                            ),
                            session=self.session,
                            comment=self.comment,
                        )
                except BaseException as error:
                    places = [
                        start + place
                        for place in self._applied_in_batch(error, end - start)
                    ]
                    if isinstance(error, BulkWriteError):
                        error = _number_in_queue(error, start)
                    if (
                        not self.ordered
                        and not in_transaction
                        and isinstance(error, BulkWriteError)
                    ):
                        # an unordered writer goes on with the next batch
                        failed.append(error)
                        applied.extend(places)
                        continue
                    failing = _failed_places(error)
                    conflict = self._conflict_of(error)
                    if in_transaction:
                        outcome = self._settle((), failing)
                    else:
                        outcome = self._settle([*applied, *places], failing)
                        if (
                            isinstance(error, BulkWriteError)
                            and result.batches
                        ):
                            # the counts tell what the whole commit wrote, the
                            # batches that went through before this one too
                            error = _merged_error([error], result)
                    outcome.driver_result = list(result.batches)
                    await self._after_failed(error, outcome)
                    self._fail(error, outcome, in_transaction, conflict)
            applied.extend(range(start, end))
            batch_parts.append((start, end, part))
            _add_batch(result, entries[0].collection, start, part)
        if failed:
            merged = _merged_error(failed, result)
            conflict = self._conflict_of(merged)
            outcome = self._settle(applied, _failed_places(merged))
            outcome.driver_result = list(result.batches)
            await self._after_failed(merged, outcome)
            self._fail(merged, outcome, False, conflict)
        sent = self._take_sent()
        done, lost, confirmed = await self._split_batch_conflicts(
            sent, batch_parts
        )
        await self._finish_applied(done, lost, confirmed=confirmed)
        return result

    def _applied_in_batch(
        self, error: BaseException, count: int
    ) -> Collection[int]:
        """The places in the batch of the operations a failed bulk write
        applied."""
        if not isinstance(error, BulkWriteError):
            # the outcome is unknown (a lost connection, a timeout)
            return range(0)
        failed = {item["index"] for item in error.details["writeErrors"]}
        if not failed:
            return range(count)
        if self.ordered:
            return range(min(failed))
        return [place for place in range(count) if place not in failed]

    async def _send_in_one_request(self) -> WriterResult:
        in_transaction = self._in_transaction()
        collections = [entry.collection for entry in self._entries]
        # the verbose results (more data) for several collections, and when
        # the queue has a write that may upsert: only they name the upserted
        # ids that an error has to list
        verbose = len(set(collections)) > 1 or any(
            isinstance(
                entry.operation, UpdateOne | UpdateMany | DriverReplaceOne
            )
            for entry in self._entries
        )
        touched: dict[str, AsyncCollection[Any]] = {}
        models: list[_WriteOperation] = []
        for entry in self._entries:
            collection = touched.get(entry.collection)
            if collection is None:
                collection = touched[entry.collection] = self._collection_of(
                    entry
                )
            namespace = f"{collection.database.name}.{collection.name}"
            models.append(_with_namespace(entry.operation, namespace))
        first = next(iter(touched.values()))
        client = first.database.client
        # the concern of the collection, when it is not the client's own
        concern = (
            first.write_concern
            if first.write_concern != client.write_concern
            else None
        )
        async with invalidates(
            *[
                (collection.name, collection.database.name)
                for collection in touched.values()
            ]
        ):
            try:
                with self._driver_arguments(self._entries):
                    result = await client.bulk_write(
                        models,
                        session=self.session,
                        ordered=self.ordered,
                        verbose_results=verbose,
                        bypass_document_validation=bool(
                            self.bypass_document_validation
                        ),
                        comment=self.comment,
                        write_concern=concern,
                    )
            except BaseException as error:
                applied = (
                    ()
                    if in_transaction
                    else _applied_by_client(error, self.ordered, len(models))
                )
                conflict = self._conflict_of(error)
                outcome = self._settle(applied, _failed_places(error))
                if isinstance(error, ClientBulkWriteException):
                    outcome.driver_result = error.partial_result
                    # the user sees the same error as on every other way
                    converted = _as_bulk_write_error(error)
                    await self._after_failed(converted, outcome)
                    self._fail(converted, outcome, in_transaction, conflict)
                await self._after_failed(error, outcome)
                self._fail(error, outcome, in_transaction, conflict)
        sent = self._take_sent()
        done, lost = self._split_client_conflicts(sent, result)
        await self._finish_applied(done, lost, confirmed=True)
        return _client_result(result, collections, verbose)

    @staticmethod
    def _split_client_conflicts(
        entries: list[_Entry], result: ClientBulkWriteResult
    ) -> tuple[list[_Entry], list[_Entry]]:
        """Split operations sent via `client.bulk_write` using the per-operation
        verbose `update_results` from the server: no post-write read is needed."""
        if not result.acknowledged or not any(
            entry.after is not None and entry.after.checks_revision
            for entry in entries
        ):
            return entries, []
        done: list[_Entry] = []
        lost: list[_Entry] = []
        update_results = result.update_results
        for place, entry in enumerate(entries):
            if entry.after is not None and entry.after.checks_revision:
                item = update_results.get(place)
                if item is None or (
                    item.matched_count == 0 and item.upserted_id is None
                ):
                    lost.append(entry)
                    continue
            done.append(entry)
        return done, lost

    async def _split_batch_conflicts(
        self,
        entries: list[_Entry],
        batch_parts: list[tuple[int, int, BulkWriteResult]],
    ) -> tuple[list[_Entry], list[_Entry], bool]:
        """Split operations sent batch-by-batch using each batch's counts first.
        Only an ambiguous batch with a partial shortfall falls back to reading
        the collection."""
        lost_ids: set[int] = set()
        needs_read: list[_Entry] = []
        for start, end, part in batch_parts:
            batch = entries[start:end]
            checked = [
                entry
                for entry in batch
                if entry.after is not None and entry.after.checks_revision
            ]
            if not checked:
                continue
            has_multi = any(
                isinstance(entry.operation, UpdateMany) for entry in batch
            )
            single_updates = [
                entry
                for entry in batch
                if isinstance(entry.operation, UpdateOne | DriverReplaceOne)
            ]
            if part.acknowledged and not has_multi:
                raw = part.bulk_api_result
                applied_updates = raw["nMatched"] + raw["nUpserted"]
                if applied_updates >= len(single_updates):
                    continue
                if applied_updates == 0 and len(checked) == len(
                    single_updates
                ):
                    lost_ids.update(id(entry) for entry in checked)
                    continue
            needs_read.extend(batch)
        confirmed = True
        if needs_read:
            _, read_lost = await self._without_conflicts(needs_read)
            if read_lost:
                lost_ids.update(id(entry) for entry in read_lost)
                confirmed = False
        done = [entry for entry in entries if id(entry) not in lost_ids]
        lost = [entry for entry in entries if id(entry) in lost_ids]
        return done, lost, confirmed

    async def _without_conflicts(
        self, entries: list[_Entry]
    ) -> tuple[list[_Entry], list[_Entry]]:
        """Split the operations the server applied into the ones that did
        their write and the ones that checked the revision of a document and
        matched no row: the server reports no error for those, and the document
        must not count as saved. The row is read once for each collection and
        compared with the revision the write was to leave."""
        # the last write of a row that does not check the revision (a
        # delete, a write over): what the row holds after it says nothing
        # about the writes before it
        last_unchecked: dict[tuple[str, Any], int] = {}
        for place, entry in enumerate(entries):
            if entry.after is not None and not entry.after.checks_revision:
                last_unchecked[entry.collection, entry.after.owner.id] = place
        checked: dict[str, list[tuple[_Entry, AfterWrite]]] = {}
        for place, entry in enumerate(entries):
            if (
                entry.after is not None
                and entry.after.checks_revision
                and last_unchecked.get(
                    (entry.collection, entry.after.owner.id), -1
                )
                < place
            ):
                checked.setdefault(entry.collection, []).append(
                    (entry, entry.after)
                )
        if not checked:
            return entries, []
        lost: list[_Entry] = []
        for group in checked.values():
            collection = self._collection_of(group[0][0]).with_options(
                read_preference=ReadPreference.PRIMARY
            )
            revision_key = revision_key_of(group[0][0].object_class)
            by_doc: dict[Any, list[tuple[_Entry, AfterWrite]]] = {}
            for entry, after in group:
                by_doc.setdefault(after.owner.id, []).append((entry, after))
            rows = {
                row["_id"]: row.get(revision_key)
                async for row in collection.find(
                    {"_id": {"$in": list(by_doc)}},
                    {revision_key: 1},
                    session=self.session,
                )
            }
            for doc_id, doc_entries in by_doc.items():
                target = _revision_of(rows.get(doc_id))
                succeeded: set[int] = set()
                for entry, after in reversed(doc_entries):
                    if target is not None and after.revision == target:
                        succeeded.add(id(entry))
                        target = after.expected_revision
                for entry, _ in doc_entries:
                    if id(entry) not in succeeded:
                        lost.append(entry)
        gone = {id(e) for e in lost}
        return [e for e in entries if id(e) not in gone], lost

    async def _finish_applied(
        self,
        done: list[_Entry],
        lost: list[_Entry],
        *,
        confirmed: bool = True,
    ) -> None:
        """Run the after-work of the applied operations and raise
        `RevisionConflictError` for any writes that did not match."""
        try:
            await _run_applied(done)
        except BaseException as error:
            if lost:
                error.add_note(
                    str(_revision_conflict(lost, confirmed=confirmed))
                )
            raise
        if lost:
            raise _revision_conflict(lost, confirmed=confirmed)

    async def _after_failed(
        self, error: BaseException, outcome: _Outcome
    ) -> None:
        """A send failed: the after-work of the operations that were applied
        before it, without the ones that matched no row by their revision."""
        done, lost = await self._without_conflicts(outcome.entries)
        outcome.entries = done
        if lost:
            error.add_note(str(_revision_conflict(lost)))
        await _after_failed_send(error, outcome)

    def _conflict_of(
        self, error: BaseException
    ) -> RevisionConflictError | None:
        """The error of a send that failed on a duplicate key of an upsert
        that looked for its row by the revision of the document: the row has
        another revision (it is the same case as a replace that matched no
        row), so the user gets the revision conflict, not the driver error."""
        if isinstance(error, BulkWriteError):
            items = error.details["writeErrors"]
            key = "index"
        elif isinstance(error, ClientBulkWriteException):
            items = error.details.get("writeErrors", [])
            key = "idx"
        else:
            return None
        if not items:
            return None
        lost: list[_Entry] = []
        for item in items:
            place = item[key]
            if (
                item.get("code") != 11000
                or place >= len(self._entries)
                or not {
                    "_id",
                    revision_key_of(self._entries[place].object_class),
                }
                & key_pattern_in(item)
            ):
                # another unique index: the driver error is the right one
                return None
            entry = self._entries[place]
            if entry.after is None or not entry.after.checks_revision:
                return None
            lost.append(entry)
        return _revision_conflict(lost)

    def _take_sent(self) -> list[_Entry]:
        """Take the operations that this commit sent out of the queue. An
        operation that was queued while the commit sent stays for the next
        one."""
        sent = self._entries[: self._sending_count]
        del self._entries[: self._sending_count]
        return sent

    def _settle(
        self, applied: Collection[int], failed_places: Collection[int] = ()
    ) -> _Outcome:
        """Take what the server applied out of the queue, given as places in
        the queue. Say which collections are applied, partly applied and
        not applied."""
        gone = set(applied)
        failing = set(failed_places)
        total: dict[str, int] = {}
        done: dict[str, int] = {}
        kept: list[_Entry] = []
        applied_entries: list[_Entry] = []
        failed_names: list[str] = []
        for place, entry in enumerate(self._entries):
            if place >= self._sending_count:
                kept.append(entry)
                continue
            total[entry.collection] = total.get(entry.collection, 0) + 1
            if place in failing and entry.collection not in failed_names:
                failed_names.append(entry.collection)
            if place in gone:
                done[entry.collection] = done.get(entry.collection, 0) + 1
                applied_entries.append(entry)
            else:
                kept.append(entry)
        self._entries[:] = kept
        outcome = _Outcome(entries=applied_entries, failed=failed_names)
        for name, count in total.items():
            finished = done.get(name, 0)
            if finished == count:
                outcome.applied.append(name)
            elif finished:
                outcome.partly.append(name)
                outcome.counts[name] = finished
            else:
                outcome.waiting.append(name)
        return outcome

    @staticmethod
    def _fail(
        error: BaseException,
        outcome: _Outcome,
        rolled_back: bool,
        conflict: RevisionConflictError | None = None,
    ) -> NoReturn:
        """Raise `error` again; a driver error goes on as a new error of the
        same class (the wrapped one for a listed class) with the outcome in
        its text. The driver's own error is not changed: it is the cause. The
        text is the short fixed one of the wrapper, never the text of the
        driver (it holds the value of the key that was refused), and then
        what the writer did. The int over 64 bits of a write is an
        `OverflowError` of the driver and goes the same way; an error of bson
        stays as it was."""
        if conflict is not None:
            raise conflict from error
        if not isinstance(error, (PyMongoError, OverflowError)):
            raise error
        kind = short_text(wrapped_class(type(error)), error)
        text = f"{kind}. {outcome.describe(rolled_back)}"
        if not rolled_back:
            text += _counts_text(error)
        raised: Any = with_text(error, text)
        outcome.attach_to(raised)
        raise raised from error


async def _do_after_work(
    entries: list[_Entry],
) -> tuple[list[tuple[str, Exception]], BaseException | None]:
    """Run the after-work of the operations the database applied, once each,
    in the order they were queued. Every operation gets its turn, whatever
    happens in the work of another one. Gives the errors of the hooks (with
    the class of the document) and the first exception that is not an
    ordinary error (a cancellation)."""
    errors: list[tuple[str, Exception]] = []
    stopper: BaseException | None = None
    for entry in entries:
        if entry.after is None:
            continue
        try:
            await entry.after.run()
        except Exception as error:
            errors.append((entry.object_class.__name__, error))
        except BaseException as stop:
            stopper = stopper or stop
    return errors, stopper


async def _run_applied(entries: list[_Entry]) -> None:
    """The after-work of the operations that a commit sent. A cancellation
    comes first; else the error of the first operation in queue order is
    raised as the same object and the others are added to it as notes."""
    errors, stopper = await _do_after_work(entries)
    if stopper is not None:
        for name, error in errors:
            stopper.add_note(f"{name}: {error!r}")
        raise stopper
    if errors:
        first = errors[0][1]
        for name, error in errors[1:]:
            first.add_note(f"{name}: {error!r}")
        raise first


async def _after_failed_send(error: BaseException, outcome: _Outcome) -> None:
    """A send failed: the operations that were applied before it still get
    their after-work. The error of the send stays the error of the call and
    the errors of the hooks are notes on it; a cancellation in a hook is
    raised after all the work is done."""
    errors, stopper = await _do_after_work(outcome.entries)
    for name, hook_error in errors:
        error.add_note(f"{name}: {hook_error!r}")
    if stopper is not None:
        raise stopper


def _revision_of(stored: Any) -> Any:
    """The revision id as the document holds it (a UUID), from what the
    driver read."""
    if isinstance(stored, Binary):
        return stored.as_uuid()
    return stored


def _revision_conflict(
    lost: list[_Entry], *, confirmed: bool = True
) -> RevisionConflictError:
    names = ", ".join(
        f"{entry.object_class.__name__} {entry.after.owner.id}"
        for entry in lost
        if entry.after is not None
    )
    if confirmed:
        message = (
            f"a queued write found no row with the revision the document had: "
            f"{names}. The row was changed by someone else, so the write was "
            "not applied"
        )
    else:
        message = (
            f"a queued write found another revision after the write: "
            f"{names}. The row was changed by someone else"
        )
    return RevisionConflictError(
        message,
        hint="Load the document again, apply your change to the fresh copy "
        "and write it again, or pass ignore_revision=True to write over the "
        "other change.",
    )


def _collection_name(object_class: "type[Document]") -> str:
    """The name that tells the collections of two classes apart."""
    return str(object_class.beanie_model.collection_name)


def _with_namespace(
    operation: _WriteOperation, namespace: str
) -> _WriteOperation:
    """The operation with the namespace the client bulk write needs. An
    operation that has one is used as it is.

    This relies on a private slot of the pymongo operation (`_namespace`):
    pymongo has no public way to copy an operation with a namespace. The
    test `test_namespace_is_set_on_copy_without_mutating_original` in
    tests/odm/bulk_writer/test_groups_and_skips.py breaks loudly when a
    pymongo release changes the slot."""
    if operation._namespace:
        return operation
    named = copy.copy(operation)
    named._namespace = namespace
    return named


def _failed_places(error: BaseException) -> set[int]:
    """The places in the queue of the operations that the server reported as
    failed (empty when the outcome is unknown)."""
    if isinstance(error, BulkWriteError):
        return {item["index"] for item in error.details["writeErrors"]}
    if isinstance(error, ClientBulkWriteException):
        return {item["idx"] for item in error.details.get("writeErrors", [])}
    return set()


def _number_in_queue(error: BulkWriteError, start: int) -> BulkWriteError:
    """A copy of the error with the places of the failed and upserted
    operations as places in the whole queue of the writer, not in the batch.
    The error of the driver is not changed: it is the cause of the copy."""
    hide_values(error)  # redact Sensitive key values
    details = {
        **error.details,
        "writeErrors": [
            {**item, "index": item["index"] + start}
            for item in error.details["writeErrors"]
        ],
        "upserted": [
            {**item, "index": item["index"] + start}
            for item in error.details["upserted"]
        ],
    }
    numbered = BulkWriteError(details)
    numbered.__cause__ = error
    return numbered


def _merged_error(
    failed: list[BulkWriteError], done: WriterResult
) -> BulkWriteError:
    """One bulk write error for the failed batches of an unordered writer,
    with the counts and the upserted ids of the batches that went through
    (`done`), so the details tell what the whole commit did. The index of an
    error is its place in the whole queue already."""
    for error in failed:
        hide_values(error)  # redact Sensitive key values
    if len(failed) == 1 and not done.batches:
        return failed[0]
    merged: dict[str, Any] = {
        "writeErrors": [],
        "writeConcernErrors": [],
        "upserted": [
            {"index": place, "_id": row_id}
            for place, row_id in done.upserted_ids.items()
        ],
        "nInserted": done.inserted_count,
        "nUpserted": done.upserted_count,
        "nMatched": done.matched_count,
        "nModified": done.modified_count,
        "nRemoved": done.deleted_count,
    }
    for error in failed:
        details = error.details
        merged["writeErrors"] += [
            dict(item) for item in details["writeErrors"]
        ]
        merged["writeConcernErrors"] += details["writeConcernErrors"]
        merged["upserted"] += [dict(item) for item in details["upserted"]]
        for key in _RAW_COUNTS:
            merged[key] += details[key]
    combined = BulkWriteError(merged)
    combined.__cause__ = failed[0]
    return combined


_COUNT_WORDS = (
    ("nInserted", "inserted"),
    ("nUpserted", "upserted"),
    ("nMatched", "matched"),
    ("nModified", "modified"),
    ("nRemoved", "removed"),
)


def _counts_text(error: BaseException) -> str:
    """The counts of a bulk write error as a sentence, "" when nothing was
    written or the error has no counts."""
    details = error.details if isinstance(error, BulkWriteError) else None
    if not isinstance(details, dict):
        return ""
    parts = [
        f"{details[key]} {word}"
        for key, word in _COUNT_WORDS
        if details.get(key)
    ]
    return f" Rows so far: {', '.join(parts)}." if parts else ""


def _as_bulk_write_error(error: ClientBulkWriteException) -> BulkWriteError:
    """The error of a client bulk write in the form of the bulk write error
    of the other ways. The driver error is its cause (`partial_result`)."""
    hide_values(error)  # redact Sensitive key values
    details = error.details
    converted = BulkWriteError(
        {
            "writeErrors": [
                {
                    **{
                        key: value
                        for key, value in item.items()
                        if key != "idx"
                    },
                    "index": item["idx"],
                }
                for item in details.get("writeErrors", [])
            ],
            "writeConcernErrors": details.get("writeConcernErrors", []),
            "nInserted": details.get("nInserted", 0),
            "nUpserted": details.get("nUpserted", 0),
            "nMatched": details.get("nMatched", 0),
            "nModified": details.get("nModified", 0),
            "nRemoved": details.get("nDeleted", 0),
            "upserted": [
                {"index": place, "_id": item.upserted_id}
                for place, item in details.get("updateResults", {}).items()
                if item.upserted_id is not None
            ],
        }
    )
    converted.__cause__ = error
    return converted


def _applied_by_client(
    error: BaseException, ordered: bool, count: int
) -> Collection[int]:
    """The places (in the whole request) of the operations that the server
    applied before a client bulk write failed. With the verbose results they
    are listed; without them they follow from the failed places."""
    if not isinstance(error, ClientBulkWriteException):
        return ()
    if error.details.get("error") is not None:
        # the outcome is unknown (a lost connection, a timeout)
        return ()
    partial = error.partial_result
    if error.verbose:
        if partial is None:
            return ()
        return (
            set(partial.insert_results)
            | set(partial.update_results)
            | set(partial.delete_results)
        )
    failed = {item["idx"] for item in error.details.get("writeErrors", [])}
    if not failed:
        return range(count)
    if ordered:
        return range(min(failed))
    return [place for place in range(count) if place not in failed]


def _add_batch(
    result: WriterResult, collection: str, start: int, part: BulkWriteResult
) -> None:
    result.batches.append(part)
    if not part.acknowledged:
        result.acknowledged = False
        return
    raw = part.bulk_api_result
    result._add(
        collection,
        inserted_count=raw["nInserted"],
        matched_count=raw["nMatched"],
        modified_count=raw["nModified"],
        deleted_count=raw["nRemoved"],
        upserted_count=raw["nUpserted"],
    )
    for place, row_id in (part.upserted_ids or {}).items():
        result.upserted_ids[start + place] = row_id


def _client_result(
    client_result: ClientBulkWriteResult,
    collections: list[str],
    verbose: bool,
) -> WriterResult:
    """The result of a client bulk write. `collections` names the collection
    of every operation. Without the verbose results (one collection) the
    totals of the driver are the sums of that collection."""
    result = WriterResult(client_result=client_result)
    if not verbose:
        result._add(
            collections[0],
            inserted_count=client_result.inserted_count,
            matched_count=client_result.matched_count,
            modified_count=client_result.modified_count,
            deleted_count=client_result.deleted_count,
            upserted_count=client_result.upserted_count,
        )
        return result
    for place in client_result.insert_results:
        result._add(collections[place], inserted_count=1)
    for place, update in client_result.update_results.items():
        upserted = int(update.upserted_id is not None)
        result._add(
            collections[place],
            matched_count=update.matched_count - upserted,
            modified_count=update.modified_count,
            upserted_count=upserted,
        )
        if upserted:
            result.upserted_ids[place] = update.upserted_id
    for place, delete in client_result.delete_results.items():
        result._add(collections[place], deleted_count=delete.deleted_count)
    return result
