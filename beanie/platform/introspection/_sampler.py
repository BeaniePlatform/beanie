"""
Reading documents from a collection for inference.

`DocumentScan` is an async iterable over documents that also keeps track of
what was read (`stats`), whether that was the whole collection (`exhausted`)
and anything worth telling the user (`notes`). It only ever reads: `find`
and `aggregate` with a lone `$sample` stage, always under `maxTimeMS`.

Strategies:

- `full`: every document, optionally capped by `max_documents`.
- `sample`: `size` random documents. If the collection is no larger than
  `size` it is simply read in full, which is cheaper and exact.
- `head`: the first `size` documents in natural order.
- `recent`: the `size` documents with the highest `_id`.

A timeout does not raise: the scan stops, keeps what it read, and says so.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast, get_args

from pymongo.errors import ExecutionTimeout, OperationFailure

from beanie.exceptions import SampleOptionsError
from beanie.platform.introspection._ir import SampleStats

SampleStrategy = Literal["sample", "head", "recent", "full"]
_STRATEGIES: tuple[str, ...] = get_args(SampleStrategy)


def parse_strategy(value: str) -> SampleStrategy:
    """Validate a string read from outside and narrow it to `SampleStrategy`."""
    if value not in _STRATEGIES:
        raise SampleOptionsError(
            f"invalid strategy {value!r}, expected one of {list(_STRATEGIES)}",
            hint='Use one of the listed strategies, for example SampleOptions(strategy="recent").',
        )
    return cast("SampleStrategy", value)


@dataclass(frozen=True, slots=True)
class SampleOptions:
    strategy: SampleStrategy = "sample"
    size: int = 1000
    max_documents: int | None = None
    max_time_ms: int = 15_000
    batch_size: int = 500
    # Only the documents this filter matches are read (for example a soft
    # delete filter). The size of the whole collection is not reported then.
    match: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.strategy not in _STRATEGIES:
            raise SampleOptionsError(
                f"invalid strategy {self.strategy!r}, "
                f"expected one of {list(_STRATEGIES)}",
                hint='Use one of the listed strategies, for example SampleOptions(strategy="recent").',
            )
        if self.size < 1:
            raise SampleOptionsError(
                f"size must be at least 1, got {self.size}",
                hint="Pass a positive number, for example SampleOptions(size=100).",
            )
        if self.max_documents is not None and self.max_documents < 1:
            raise SampleOptionsError(
                f"max_documents must be at least 1, got {self.max_documents}",
                hint="Pass a positive number, for example SampleOptions(max_documents=10000).",
            )
        if self.max_time_ms < 1:
            raise SampleOptionsError(
                f"max_time_ms must be at least 1, got {self.max_time_ms}",
                hint="Pass a positive number of milliseconds, for example SampleOptions(max_time_ms=5000).",
            )
        if self.batch_size < 1:
            raise SampleOptionsError(
                f"batch_size must be at least 1, got {self.batch_size}",
                hint="Pass a positive number, for example SampleOptions(batch_size=500).",
            )


class DocumentScan:
    """
    Async iterable over the documents chosen by `options`.

    `collection` is an `AsyncCollection`; it is typed loosely on purpose so
    tests can use small fakes. Iterate it once, then read `stats`,
    `exhausted` and `notes`.
    """

    def __init__(self, collection: Any, options: SampleOptions) -> None:
        self._collection = collection
        self._options = options
        self._sampled = 0
        self._estimated_total: int | None = None
        self._exhausted = False
        self._notes: list[str] = []

    @property
    def stats(self) -> SampleStats:
        return SampleStats(
            sampled=self._sampled,
            estimated_total=self._estimated_total,
            strategy=self._options.strategy,
        )

    @property
    def exhausted(self) -> bool:
        """True when every document of the collection was read."""
        return self._exhausted

    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._iterate()

    async def _estimate(self) -> int | None:
        if self._options.match:
            return None
        try:
            return await self._collection.estimated_document_count()
        except OperationFailure:
            # metadata only: views and some deployments do not support it
            return None

    async def _iterate(self) -> AsyncIterator[dict[str, Any]]:
        options = self._options
        self._sampled = 0
        self._exhausted = False
        self._notes = []
        self._estimated_total = await self._estimate()

        use_sample_stage = options.strategy == "sample" and (
            self._estimated_total is None
            or options.size < self._estimated_total
        )

        cursor: Any = None
        try:
            bound = 0
            if use_sample_stage:
                bound = options.size
                head = (
                    [{"$match": dict(options.match)}] if options.match else []
                )
                cursor = await self._collection.aggregate(
                    [*head, {"$sample": {"size": options.size}}],
                    maxTimeMS=options.max_time_ms,
                    batchSize=options.batch_size,
                )
            else:
                bound = (
                    options.max_documents
                    if options.strategy == "full"
                    else options.size
                ) or 0
                kwargs: dict[str, Any] = {
                    "batch_size": options.batch_size,
                    "max_time_ms": options.max_time_ms,
                }
                if bound:
                    # one extra document tells us whether we stopped early
                    kwargs["limit"] = bound + 1
                if options.strategy == "recent":
                    kwargs["sort"] = [("_id", -1)]
                cursor = self._collection.find(
                    dict(options.match or {}), **kwargs
                )

            async for document in cursor:
                if bound and self._sampled >= bound:
                    if options.strategy == "full":
                        self._notes.append(
                            f"stopped after max_documents={bound}; the "
                            "collection has more documents"
                        )
                    return
                self._sampled += 1
                yield document
            self._exhausted = not use_sample_stage or self._sampled < bound
        except ExecutionTimeout:
            self._notes.append(
                f"timed out after {self._sampled} documents "
                f"(max_time_ms={options.max_time_ms})"
            )
        finally:
            close = getattr(cursor, "close", None)
            if close is not None:
                await close()
