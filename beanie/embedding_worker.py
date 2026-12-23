"""
A worker that keeps vectors up to date for changes Beanie does not see:
operator updates (`.update(Set(...))`) and writes from other programs.

It follows a MongoDB change stream, so it needs a replica set (or Atlas).
Run exactly ONE worker per collection, in its own process or task, never
from every application instance, or every change is embedded once per
instance. The worker takes a lease (a document in the
`_beanie_embedding_worker` collection, `<collection>:lease`, renewed in the
background, ending by itself 30 seconds after the worker dies); a second
worker on the same collection stops at once with
`EmbeddingWorkerRunningError`, and a worker that loses its lease stops.

```python
await init_beanie(database=db, document_models=[Product])
await run_embedding_worker(Product)  # runs until cancelled
```

or, from a shell:

```
beanie embedding-worker myapp.models:Product \\
    --connection-string-env BEANIE_URI --database shop
```

(`--connection-string-file` works too; `--connection-string` puts the
password in the process list.)

How it decides that a vector is stale: with a `fingerprint` on the index,
the hash of the text is compared with the stored one. Without it, a vector
is stale when the text changed and the vector did not in the same change.
That is only visible for updates: a document that is inserted or replaced
with its old vector and a new text looks up to date, so set `fingerprint` on
the index if documents are replaced from outside (the worker logs a warning
at start for an index without one).
The vector is written back only if the text is still the one that was
embedded, so a newer change is never overwritten.

A text that the provider refuses for good (`ValueError`, HTTP 400, 413 or
422) does not stop the worker: the batch is split until the text stands
alone, the other texts are embedded, and the document id is written to
`<collection>:failed` in the `_beanie_embedding_worker` collection (field
`ids`; the text is not kept). A wrong key, an error that waiting can fix after
the retries, or a batch where every text is refused stops the worker.

Where it stops is remembered in the `_beanie_embedding_worker` collection
of the same database, one document per collection, so a restart continues
where the last run ended. The first run starts from now; use
`Model.reembed()` for what is already there. If the saved position is gone
(the worker was down longer than the oplog keeps history; the server
answers with error 286, 280 or 136), an index with a
fingerprint is brought up to date with `reembed_stale()`; without one the
worker stops with `EmbeddingResumeLostError`.
"""

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError, OperationFailure

from beanie._numbers import number_of
from beanie._odm.embedding import (
    _require_embedding_indexes,
    paths_overlap,
    source_fingerprint,
    source_of,
)
from beanie._odm.fields.vector import VectorIndex
from beanie._odm.utils.typing import get_path, stored_path
from beanie.documents import Document
from beanie.exceptions import (
    BeanieError,
    EmbeddingDimensionError,
    EmbeddingResumeLostError,
    EmbeddingWorkerRunningError,
    StateError,
    UsageError,
)

__all__ = ["run_embedding_worker"]


logger = logging.getLogger("beanie.embedding_worker")

TOKEN_COLLECTION = "_beanie_embedding_worker"
_POLL_MS = 200
_LEASE_SECONDS = 30.0
# one year: the lease goes to the server as whole milliseconds in an 8-byte
# integer, and a lease that long is no lease
MAX_LEASE_SECONDS = 365 * 24 * 3600.0
# flushes in a row where every text was refused, one by one, before the worker
# stops: the cause is then the provider or the request, not the texts
_MAX_REFUSED_FLUSHES = 5
_EVENT_TYPES = ["insert", "update", "replace"]
# Server codes that say the saved position cannot be resumed:
# ChangeStreamFatalError, CappedPositionLost, ChangeStreamHistoryLost.
# Any other OperationFailure (permissions, an election, a bad pipeline) is
# not about the position and must not throw it away.
_RESUME_LOST_CODES = frozenset({280, 136, 286})


# An HTTP status that waiting can fix: request timeout, conflict, rate limit
# and every server error. Any other status (400, 401, 403, 404) is a
# request that will fail the same way again.
_RETRY_STATUS = frozenset({408, 409, 429})


def _is_http_transport_error(error: Exception) -> bool:
    """
    Whether the error is a `TransportError` of an HTTP client library. The
    client of a provider may be `httpx2` (ours) or the original `httpx` (the
    libraries of the providers bring it), so the class is found by name in
    the bases of the error, and neither library is imported here.
    """
    return any(
        base.__name__ == "TransportError"
        and base.__module__.split(".")[0] in ("httpx", "httpx2")
        for base in type(error).__mro__
    )


def _is_transient(error: Exception) -> bool:
    """
    Whether a failed provider call is worth repeating: a network error, a
    timeout, a rate limit or a server error. A programming error or a
    refusal (a wrong key, a bad request) fails the same way again, so it is
    raised at once instead of after seconds of back-off.
    """
    if isinstance(error, (OSError, TimeoutError)):
        return True
    if _is_http_transport_error(error):
        return True
    try:
        from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
    except ImportError:
        return False
    if isinstance(error, ModelHTTPError):
        return error.status_code in _RETRY_STATUS or error.status_code >= 500
    return isinstance(error, ModelAPIError)


# An HTTP status that says "this request body is refused": the text is too
# long or unusable. 401, 403 and 404 are about the key, the rights or the
# model: they refuse every text and must stop the worker.
_TEXT_STATUS = frozenset({400, 413, 422})


def _is_text_refusal(error: Exception) -> bool:
    """
    Whether the provider refused the request because of a text in it: a
    `ValueError` or a 400, 413 or 422 answer. Waiting does not help, but the
    other texts of the batch may be fine. Everything else that is not
    transient (a wrong key, a programming error) is raised as it is.
    """
    if isinstance(error, BeanieError):
        return False  # a Beanie error is not an answer of the provider
    if isinstance(error, ValueError):
        return True
    try:
        from pydantic_ai.exceptions import ModelHTTPError
    except ImportError:
        return False
    return (
        isinstance(error, ModelHTTPError) and error.status_code in _TEXT_STATUS
    )


def _touches(changed: Sequence[str], key: str) -> bool:
    return any(paths_overlap(path, key) for path in changed)


class _Worker:
    def __init__(
        self,
        model: type[Document],
        indexes: list[VectorIndex],
        batch_size: int,
        max_wait: float,
        retries: int,
        lease_seconds: float = _LEASE_SECONDS,
    ) -> None:
        self.model = model
        self.indexes = indexes
        self.batch_size = batch_size
        self.max_wait = max_wait
        self.retries = retries
        self.collection = model.get_pymongo_collection()
        self.tokens = self.collection.database[TOKEN_COLLECTION]
        self.token_id = self.collection.name
        self.lease_id = f"{self.collection.name}:lease"
        self.failed_id = f"{self.collection.name}:failed"
        self.lease_seconds = lease_seconds
        self.owner = uuid.uuid4().hex
        self.lease_lost: EmbeddingWorkerRunningError | None = None
        self._refused_flushes = 0
        # the end of the lease term on the clock of this process: the lease
        # is asked for before the server answers, so the real end is later
        self._valid_until = 0.0
        # (document id, index name) -> (text seen, index); the newest
        # change of a document replaces the older one
        self.pending: dict[tuple[Any, str], tuple[str, VectorIndex]] = {}
        # (document id, index name) -> (the empty text seen, index): the
        # vector and the fingerprint of a row whose text became empty are
        # cleared. The newest change of a document wins,
        # so a key is in `pending` or here, not in both.
        self.clearing: dict[tuple[Any, str], tuple[Any, VectorIndex]] = {}
        self.pending_since = 0.0
        self.saved_token: Any = None
        self.confirmed = False

    def _key(self, path: str) -> str:
        return stored_path(self.model, path)

    async def _take_lease(self) -> bool:
        """
        Take the lease, or extend it when this worker already holds it.
        Free means: no lease document, an expired one, or one of this worker.
        The server's own clock decides about the expiry, so the clocks of
        the machines of two workers do not matter.
        """
        asked = time.monotonic()
        # $expr is not allowed in an upsert, so the lease document is
        # created first (never held), then taken with a conditional update.
        with contextlib.suppress(DuplicateKeyError):
            await self.tokens.update_one(
                {"_id": self.lease_id},
                {
                    "$setOnInsert": {
                        "owner": None,
                        "expires_at": datetime(1970, 1, 1, tzinfo=UTC),
                    }
                },
                upsert=True,
            )
        taken = await self.tokens.find_one_and_update(
            {
                "_id": self.lease_id,
                "$expr": {
                    "$or": [
                        {"$eq": ["$owner", self.owner]},
                        {"$lt": ["$expires_at", "$$NOW"]},
                    ]
                },
            },
            [
                {
                    "$set": {
                        "owner": self.owner,
                        "expires_at": {
                            "$dateAdd": {
                                "startDate": "$$NOW",
                                "unit": "millisecond",
                                "amount": int(self.lease_seconds * 1000),
                            }
                        },
                    }
                }
            ],
            return_document=ReturnDocument.AFTER,
        )
        if taken is not None:
            self._valid_until = asked + self.lease_seconds
        return taken is not None

    def _check_lease_term(self) -> None:
        """Refuse to write when the term of the lease has passed on the clock
        of this process (a long pause: another worker may hold the lease
        by now). The renewal of the lease is what gives a new term."""
        if time.monotonic() >= self._valid_until:
            raise EmbeddingWorkerRunningError(
                f"{self.model.__name__}: the lease '{self.lease_id}' of "
                "this worker ran out (it was not renewed within "
                f"{self.lease_seconds:g} seconds, for example after a long "
                "pause of the process), so nothing is written any more. "
                "Stopping so that the changes are not embedded twice.",
                hint="Start the worker again; keep the process awake so the lease is renewed.",
            )

    async def acquire_lease(self) -> None:
        if not await self._take_lease():
            raise EmbeddingWorkerRunningError(
                f"{self.model.__name__}: another embedding worker holds the "
                f"lease '{self.lease_id}' in '{TOKEN_COLLECTION}'. Run one "
                "worker per collection. If that worker died, the lease ends "
                f"by itself within {self.lease_seconds:g} seconds.",
                hint="Stop the other worker, or wait for its lease to end, then start this one.",
            )

    async def renew_lease(self) -> None:
        if not await self._take_lease():
            raise EmbeddingWorkerRunningError(
                f"{self.model.__name__}: this worker lost its lease "
                f"'{self.lease_id}' (it was not renewed in time, for example "
                "after a long pause of the process) and another worker took "
                "it. Stopping so that the changes are not embedded twice.",
                hint="Start the worker again; run one worker for each collection.",
            )

    async def _keep_lease(self, main: "asyncio.Task[Any]") -> None:
        """
        Renew the lease while the worker runs (a scan or a slow provider
        call must not let it expire). If it was lost, stop the worker.
        A renewal that fails for another reason (the server is not
        reachable, an election) is repeated at short intervals: the lease
        is still good until its term ends. When the term has passed without
        one good renewal, the worker stops with an error, never silently.
        """
        last_good = time.monotonic()
        delay = self.lease_seconds / 3
        while True:
            await asyncio.sleep(delay)
            left = max(last_good + self.lease_seconds - time.monotonic(), 0.0)
            term = asyncio.timeout(left)
            try:
                # a call that hangs must not outlive the term of the lease
                async with term:
                    await self.renew_lease()
            except EmbeddingWorkerRunningError as exc:
                self.lease_lost = exc
                main.cancel()
                return
            except Exception as exc:
                if (
                    term.expired()
                    or time.monotonic() - last_good >= self.lease_seconds
                ):
                    lost = EmbeddingWorkerRunningError(
                        f"{self.model.__name__}: this worker could not "
                        f"renew its lease '{self.lease_id}' for "
                        f"{self.lease_seconds:g} seconds "
                        f"({type(exc).__name__}: {exc}), so the lease may "
                        "have run out and another worker may have taken it. "
                        "Stopping so that the changes are not embedded twice.",
                        hint="Check the connection to the database and start the worker again.",
                    )
                    lost.__cause__ = exc
                    self.lease_lost = lost
                    main.cancel()
                    return
                logger.warning(
                    "%s: the lease could not be renewed (%s: %s), trying "
                    "again",
                    self.model.__name__,
                    type(exc).__name__,
                    exc,
                )
                delay = self.lease_seconds / 10
            else:
                last_good = time.monotonic()
                delay = self.lease_seconds / 3

    async def release_lease(self) -> None:
        await self.tokens.delete_one(
            {"_id": self.lease_id, "owner": self.owner}
        )

    async def load_token(self) -> Any:
        saved = await self.tokens.find_one({"_id": self.token_id})
        return saved["token"] if saved else None

    async def save_token(self, token: Any) -> None:
        if token is None or token == self.saved_token:
            return
        self._check_lease_term()

        async def write(session: Any) -> None:
            # touching the lease document makes this write conflict with
            # the take-over of the lease by another worker: one of the two
            # transactions ends, so an old position never lands over the
            # position of the worker that holds the lease now
            touched = await self.tokens.update_one(
                {"_id": self.lease_id, "owner": self.owner},
                {"$set": {"checked_at": datetime.now(UTC)}},
                session=session,
            )
            if touched.matched_count == 0:
                raise EmbeddingWorkerRunningError(
                    f"{self.model.__name__}: this worker lost its lease "
                    f"'{self.lease_id}' and does not save its position. "
                    "Stopping so that the changes are not embedded twice.",
                    hint="Start the worker again; run one worker for each collection.",
                )
            await self.tokens.replace_one(
                {"_id": self.token_id},
                {"token": token, "updated_at": datetime.now(UTC)},
                upsert=True,
                session=session,
            )

        async with self.tokens.database.client.start_session() as session:
            await session.with_transaction(write)
        self.saved_token = token

    def _stale(
        self, index: VectorIndex, event: Mapping[str, Any]
    ) -> str | None:
        """The text to embed if this change left the index's vector stale."""
        document = event.get("fullDocument")
        if document is None:
            return None
        source = source_of(index)
        source_key = self._key(source)
        vector_key = self._key(index.path)
        operation = event["operationType"]
        if operation == "update":
            description = event["updateDescription"]
            changed = [
                *description.get("updatedFields", {}),
                *description.get("removedFields", []),
            ]
            if not _touches(changed, source_key):
                return None
        else:
            changed = []
        text = get_path(document, source_key)
        if not isinstance(text, str) or not text.strip():
            return None
        vector = get_path(document, vector_key)
        if vector is None:
            return text
        if index.fingerprint is not None:
            stored = get_path(document, self._key(index.fingerprint))
            fresh = source_fingerprint(
                index.prepare_text(text), index.on_overflow
            )
            return text if stored != fresh else None
        if operation == "update" and not _touches(changed, vector_key):
            return text
        return None

    def _emptied(
        self, index: VectorIndex, event: Mapping[str, Any]
    ) -> tuple[Any] | None:
        """`(text,)` when this change emptied the text of a row that still
        holds a vector that was made from a text, else None. A row that was
        empty from the start, and a change that does not touch the text, are
        not touched. A vector written in the same change stays."""
        document = event.get("fullDocument")
        if document is None:
            return None
        source = source_of(index)
        source_key = self._key(source)
        vector_key = self._key(index.path)
        text = get_path(document, source_key)
        if isinstance(text, str) and text.strip():
            return None
        vector = get_path(document, vector_key)
        stored = (
            get_path(document, self._key(index.fingerprint))
            if index.fingerprint is not None
            else None
        )
        if vector is None and stored is None:
            return None
        if event["operationType"] == "update":
            description = event["updateDescription"]
            changed = [
                *description.get("updatedFields", {}),
                *description.get("removedFields", []),
            ]
            if not _touches(changed, source_key) or _touches(
                changed, vector_key
            ):
                return None
            return (text,)
        # an insert or a replace has no baseline: only a stored fingerprint
        # shows that the vector came from a text
        return (text,) if stored is not None else None

    def add(self, event: Mapping[str, Any]) -> None:
        for index in self.indexes:
            key = event["documentKey"]["_id"], index.name
            text = self._stale(index, event)
            if text is not None:
                self._wait()
                self.clearing.pop(key, None)
                self.pending[key] = (text, index)
                continue
            emptied = self._emptied(index, event)
            if emptied is not None:
                self._wait()
                self.pending.pop(key, None)
                self.clearing[key] = (emptied[0], index)

    def _wait(self) -> None:
        """A change is queued: the time to the flush counts from the first."""
        if not self.waiting():
            self.pending_since = time.monotonic()

    def waiting(self) -> bool:
        """Whether a change is queued that the next flush writes."""
        return bool(self.pending or self.clearing)

    def due(self) -> bool:
        if not self.waiting():
            return False
        return (
            len(self.pending) + len(self.clearing) >= self.batch_size
            or time.monotonic() - self.pending_since >= self.max_wait
        )

    async def _embed(self, index: VectorIndex, texts: list[str]) -> Any:
        if index.embedder is None:
            raise StateError(
                f"the index '{index.name}' has no embedder",
                hint="This is a bug in Beanie: report it.",
            )
        attempt = 0
        while True:
            try:
                result = await index.embedder.embed_documents(
                    [index.prepare_text(text) for text in texts],
                    settings=index.provider_settings(),
                )
                return list(result.embeddings)
            except EmbeddingDimensionError:
                raise
            except Exception as exc:
                if attempt >= self.retries or not _is_transient(exc):
                    raise
                delay = 0.5 * 2**attempt
                logger.warning(
                    "embedding failed (attempt %s), retrying in %ss",
                    attempt + 1,
                    delay,
                    exc_info=True,
                )
                await asyncio.sleep(delay)
            attempt += 1

    async def _embed_isolating(
        self, index: VectorIndex, items: list[tuple[Any, str]]
    ) -> tuple[list[tuple[Any, str, Any]], list[tuple[Any, Exception]]]:
        """
        Embed `items` (document id, text). When the provider refuses the
        batch because of a text (see `_is_text_refusal`), the batch is split
        in halves until the refused texts stand alone. Gives the embedded
        items with their vectors and the refused ones with the error. Any
        other error is raised: the worker stops. So is the refusal of every
        text, and of the texts of `_MAX_REFUSED_FLUSHES` flushes in a row:
        then the cause is not a text but the request or the provider (a wrong
        model name answers 400 to everything).
        """
        good, bad = await self._split(index, items)
        if good:
            self._refused_flushes = 0
        elif bad:
            self._refused_flushes += 1
            if len(items) > 1 or self._refused_flushes >= _MAX_REFUSED_FLUSHES:
                raise bad[0][1]
        return good, bad

    async def _split(
        self, index: VectorIndex, items: list[tuple[Any, str]]
    ) -> tuple[list[tuple[Any, str, Any]], list[tuple[Any, Exception]]]:
        try:
            vectors = await self._embed(index, [text for _, text in items])
        except Exception as exc:
            if not _is_text_refusal(exc):
                raise
            if len(items) == 1:
                return [], [(items[0][0], exc)]
            middle = len(items) // 2
            good_a, bad_a = await self._split(index, items[:middle])
            good_b, bad_b = await self._split(index, items[middle:])
            return good_a + good_b, bad_a + bad_b
        if len(vectors) != len(items):
            raise EmbeddingDimensionError(
                f"{self.model.__name__}: the embedder returned "
                f"{len(vectors)} vectors for {len(items)} texts",
                hint="Check that the embedder returns one vector for each text it was given.",
            )
        return [
            (doc_id, text, vector)
            for (doc_id, text), vector in zip(items, vectors, strict=True)
        ], []

    async def _record_failed(
        self, refused: list[tuple[Any, Exception]]
    ) -> None:
        """Write the ids of documents whose text the provider refuses to
        `<collection>:failed` (once each); the text is not kept."""
        for doc_id, exc in refused:
            logger.warning(
                "%s: the provider refuses the text of document %s (%s), "
                "it is skipped and its id is listed in '%s' in '%s'",
                self.model.__name__,
                doc_id,
                type(exc).__name__,
                self.failed_id,
                TOKEN_COLLECTION,
                exc_info=exc,
            )
        await self.tokens.update_one(
            {"_id": self.failed_id},
            {
                "$addToSet": {"ids": {"$each": [d for d, _ in refused]}},
                "$set": {
                    "updated_at": datetime.now(UTC),
                    "last_error": type(refused[-1][1]).__name__,
                },
            },
            upsert=True,
        )

    async def flush(self) -> None:
        self._check_lease_term()
        by_index: dict[str, list[tuple[Any, str]]] = {}
        indexes: dict[str, VectorIndex] = {}
        for (doc_id, name), (text, index) in self.pending.items():
            by_index.setdefault(name, []).append((doc_id, text))
            indexes[name] = index
        for name, items in by_index.items():
            index = indexes[name]
            source = source_of(index)
            embedded, refused = await self._embed_isolating(index, items)
            operations = []
            for doc_id, text, vector in embedded:
                if len(vector) != index.dimensions:
                    raise EmbeddingDimensionError(
                        f"{self.model.__name__}: the embedder returned a "
                        f"vector of {len(vector)} dimensions but VectorIndex "
                        f"'{index.name}' declares {index.dimensions}",
                        hint="Set the dimensions of the VectorIndex to the size the embedder returns, or change the embedder.",
                    )
                values: dict[str, Any] = {
                    self._key(index.path): [float(x) for x in vector]
                }
                if index.fingerprint is not None:
                    values[self._key(index.fingerprint)] = source_fingerprint(
                        index.prepare_text(text), index.on_overflow
                    )
                operations.append(
                    UpdateOne(
                        {"_id": doc_id, self._key(source): text},
                        {"$set": values},
                    )
                )
            if operations:
                # the provider call may have been slow: ask again
                self._check_lease_term()
                await self.collection.bulk_write(operations, ordered=False)
            if refused:
                await self._record_failed(refused)
        await self._flush_clears()
        self.pending = {}
        self.clearing = {}

    async def _flush_clears(self) -> None:
        """Write None to the vector and the fingerprint of the rows whose
        text became empty, if the row still holds the empty text that was
        seen (a text written meanwhile is for the next change event)."""
        operations = []
        for (doc_id, _), (seen, index) in self.clearing.items():
            source = source_of(index)
            values: dict[str, Any] = {self._key(index.path): None}
            if index.fingerprint is not None:
                values[self._key(index.fingerprint)] = None
            operations.append(
                UpdateOne(
                    {"_id": doc_id, self._key(source): seen},
                    {"$set": values},
                )
            )
        if operations:
            self._check_lease_term()
            await self.collection.bulk_write(operations, ordered=False)

    def _can_scan(self) -> bool:
        return any(index.fingerprint is not None for index in self.indexes)

    async def run(self, started: asyncio.Event | None) -> None:
        await self.acquire_lease()
        main = asyncio.current_task()
        if main is None:
            raise StateError(
                "the embedding worker runs outside of a task",
                hint="This is a bug in Beanie: report it.",
            )
        keeper = asyncio.create_task(self._keep_lease(main))
        try:
            self._warn_about_missing_fingerprints()
            await self._run(started)
        except asyncio.CancelledError:
            if self.lease_lost is not None:
                raise self.lease_lost from self.lease_lost.__cause__
            raise
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
            if self.lease_lost is None:
                try:
                    await asyncio.shield(self.release_lease())
                except Exception:
                    # the lease ends by its time anyway; the log has the cause
                    logger.exception("the lease could not be released")

    def _warn_about_missing_fingerprints(self) -> None:
        for index in self.indexes:
            if index.fingerprint is None:
                logger.warning(
                    "%s: index '%s' has no fingerprint, so a document that "
                    "is inserted or replaced with its old vector and a new "
                    "text is taken as up to date (only an update that "
                    "changes the text and not the vector is noticed). Set "
                    "fingerprint= on the index to catch replace as well.",
                    self.model.__name__,
                    index.name,
                )

    async def _run(self, started: asyncio.Event | None) -> None:
        token = await self.load_token()
        self.saved_token = token
        scan = False
        while True:
            self.confirmed = False
            try:
                await self._session(token, started, scan)
                return
            except OperationFailure as exc:
                if (
                    token is None
                    or self.confirmed
                    or exc.code not in _RESUME_LOST_CODES
                ):
                    raise
                if not self._can_scan():
                    raise EmbeddingResumeLostError(
                        f"{self.model.__name__}: the saved position of the "
                        "worker is no longer in the change history and the "
                        "index has no fingerprint, so changes made while "
                        "the worker was down cannot be found. Run "
                        f"{self.model.__name__}.reembed() and delete the "
                        f"'{self.token_id}' document in "
                        f"'{TOKEN_COLLECTION}' to start again.",
                        hint="Run the reembed() the text names, delete the token document, and start the worker again.",
                    ) from exc
                logger.warning(
                    "%s: the saved position is gone, scanning with "
                    "reembed_stale()",
                    self.model.__name__,
                )
                await self.tokens.delete_one({"_id": self.token_id})
                self.saved_token = None
                token = None
                scan = True

    async def _session(
        self, token: Any, started: asyncio.Event | None, scan: bool
    ) -> None:
        options: dict[str, Any] = {
            "full_document": "updateLookup",
            "max_await_time_ms": _POLL_MS,
        }
        if token is not None:
            options["resume_after"] = token
        stream = await self.collection.watch(
            [{"$match": {"operationType": {"$in": _EVENT_TYPES}}}], **options
        )
        async with stream:
            # the position of the empty stream, saved at once: a change made
            # right after the start is not lost if the first run fails
            await self.save_token(stream.resume_token)
            if started is not None:
                started.set()
            if scan:
                await self.model.reembed_stale(batch_size=self.batch_size)
            await self._follow(stream)

    async def _follow(self, stream: Any) -> None:
        while True:
            event = await stream.try_next()
            self.confirmed = True
            if event is not None:
                self.add(event)
            if self.due():
                await self.flush()
            if not self.waiting():
                await self.save_token(stream.resume_token)


def _check_options(
    *,
    batch_size: Any,
    max_wait: Any,
    retries: Any,
    lease_seconds: Any,
) -> None:
    """Refuse a value that would loop, never embed or end the lease at once.
    The same check runs for the function and for the command line."""

    def number(
        name: str,
        value: Any,
        minimum: float,
        whole: bool,
        maximum: float | None = None,
    ) -> None:
        kind = "a whole number" if whole else "a finite number"
        valid = (
            isinstance(value, int if whole else (int, float))
            and number_of(value) is not None
            and value >= minimum
            and (maximum is None or value <= maximum)
        )
        if not valid:
            limit = "" if maximum is None else f" and at most {maximum:g}"
            raise UsageError(
                f"{name} must be {kind} of at least {minimum:g}{limit}, got "
                f"{value!r}",
                hint=f"Leave {name} out to use its default, or give "
                f"{kind} from {minimum:g}{limit}.",
            )

    number("batch_size", batch_size, 1, whole=True)
    number("max_wait", max_wait, 0, whole=False)
    number("retries", retries, 0, whole=True)
    number(
        "lease_seconds",
        lease_seconds,
        1,
        whole=False,
        maximum=MAX_LEASE_SECONDS,
    )


async def run_embedding_worker(
    model: type[Document],
    *,
    batch_size: int = 32,
    max_wait: float = 2.0,
    retries: int = 3,
    started: asyncio.Event | None = None,
    lease_seconds: float = _LEASE_SECONDS,
) -> None:
    """
    Keep the vectors of `model` up to date from its change stream, until
    cancelled. See the module documentation; run one per collection.

    :param model: an initialized Document with a `VectorIndex` that has a
        `source` and an `embedder`.
    :param batch_size: stale documents embedded per provider call.
    :param max_wait: seconds a change waits for others to batch with it.
    :param retries: how often a failing provider call is retried. Only a
        network error, a timeout, a rate limit (429) or a server error is
        retried; any other error is raised at once.
    :param started: optional event, set once the change stream is open.
    :param lease_seconds: how long the lease of the worker lasts without
        being renewed (at least 1).
    :raises UsageError: an option is out of range (see the parameters).
    :raises SearchDefinitionError: the model has no embedding index.
    :raises EmbeddingResumeLostError: see the module documentation.
    :raises EmbeddingWorkerRunningError: another worker holds the lease of
        this collection, or this worker lost its own.
    """
    _check_options(
        batch_size=batch_size,
        max_wait=max_wait,
        retries=retries,
        lease_seconds=lease_seconds,
    )
    indexes = _require_embedding_indexes(model)
    worker = _Worker(
        model, indexes, batch_size, max_wait, retries, lease_seconds
    )
    await worker.run(started)
