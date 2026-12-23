from collections.abc import Callable, Coroutine
from typing import Any, Protocol, TypeAlias, assert_type

from beanie import Document
from beanie._odm.state import require_saved_state

BoundAsyncMethod: TypeAlias = Callable[
    [Document, str, int], Coroutine[Any, Any, Document]
]


async def _an_async_method(
    self: Document, label: str, count: int, /
) -> Document:
    raise NotImplementedError


an_async_method: BoundAsyncMethod = _an_async_method


def check_require_saved_state() -> None:
    assert_type(require_saved_state(an_async_method), BoundAsyncMethod)


class DocumentWriteCallable(Protocol):
    def __call__(self, instance: Document, /) -> Any: ...


def check_document_write_methods() -> None:
    insert_fn: DocumentWriteCallable = Document.insert
    save_fn: DocumentWriteCallable = Document.save
    replace_fn: DocumentWriteCallable = Document.replace
    _ = (insert_fn, save_fn, replace_fn)
