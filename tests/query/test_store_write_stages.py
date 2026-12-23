"""Feature tests: a saved query never has a write stage."""

import pytest

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.feature

COPY = {"collection": "orders", "pipeline": [{"$out": "archive"}]}


def test_the_store_does_not_keep_a_query_that_writes() -> None:
    store = QueryStore()
    with pytest.raises(MalformedQueryError) as caught:
        store.save("copy", COPY)
    assert caught.value.message == (
        "queries only read; a query that writes ($out, $merge) is neither run nor saved"
    )
    assert caught.value.beanie_hint == (
        "Use the reading part; change documents with the change tool or on their own page."
    )
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_the_store_does_not_save_a_query_that_writes_for_a_person() -> (
    None
):
    store = QueryStore()
    with pytest.raises(MalformedQueryError, match="queries only read"):
        await store.asave("copy", COPY, user="ann", on={"orders", "archive"})
    assert store.names(user="ann", on=ALL_COLLECTIONS) == []
