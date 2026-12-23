"""Protocol-compliant test embedders and worker helpers for tests/odm/embedding/ (no models)."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from beanie.documents import Document
from beanie.embedding_worker import run_embedding_worker


@dataclass
class EmbedResult:
    """Minimal result shape expected by EmbeddingProvider callers."""

    embeddings: list[list[float]]


@dataclass
class RecordingEmbedder:
    """Deterministic EmbeddingProvider implementation that records calls."""

    dimensions: int = 3
    broken: bool = False
    drop_last_vector: bool = False
    vector_length: int | None = None
    hook: Callable[[], Awaitable[None]] | None = None
    calls: list[tuple[str, list[str], dict[str, Any] | None]] = field(
        default_factory=list
    )

    def reset(self) -> None:
        self.broken = False
        self.drop_last_vector = False
        self.vector_length = None
        self.hook = None
        self.calls.clear()

    def _vector(self, text: str) -> list[float]:
        size = (
            self.vector_length
            if self.vector_length is not None
            else self.dimensions
        )
        base = [float(len(text)), float(ord(text[0])), 0.0]
        if size <= len(base):
            return base[:size]
        return base + [0.0] * (size - len(base))

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        texts = [documents] if isinstance(documents, str) else list(documents)
        self.calls.append(("documents", texts, settings))
        if self.broken:
            raise RuntimeError("the embedder is down")
        vectors = [self._vector(text) for text in texts]
        if self.drop_last_vector:
            vectors = vectors[:-1]
        if self.hook is not None:
            await self.hook()
        return EmbedResult(vectors)

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        texts = [query] if isinstance(query, str) else list(query)
        self.calls.append(("query", texts, settings))
        if self.broken:
            raise RuntimeError("the embedder is down")
        return EmbedResult([self._vector(text) for text in texts])


class UnusedEmbedder:
    """EmbeddingProvider that fails if ever invoked (for definition-only tests)."""

    async def embed_documents(
        self,
        documents: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        raise AssertionError("provider should not be called")

    async def embed_query(
        self,
        query: str | Sequence[str],
        *,
        settings: dict[str, Any] | None = None,
    ) -> EmbedResult:
        raise AssertionError("provider should not be called")


async def wait_until(
    check: Callable[[], Awaitable[bool]], timeout: float = 15.0
) -> None:
    """Poll `check()` until it returns True or `timeout` seconds elapse."""
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(0.05)


class RunningWorker:
    """An embedding worker task, started with its change stream open."""

    def __init__(self, model: type[Document], **options: Any) -> None:
        self.started = asyncio.Event()
        self.task = asyncio.create_task(
            run_embedding_worker(
                model,
                batch_size=options.pop("batch_size", 10),
                max_wait=options.pop("max_wait", 0.2),
                started=self.started,
                **options,
            )
        )

    async def __aenter__(self) -> "RunningWorker":
        await asyncio.wait(
            [asyncio.ensure_future(self.started.wait()), self.task],
            timeout=15,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if self.task.done():
            self.task.result()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    async def stop(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task
