"""Backing store failure handling: database errors surface as
QueryStoreUnavailableError (an ExternalError, not MalformedQueryError) with a
hint and cause, while programming bugs in a backing propagate untouched."""

import logging
from collections.abc import Mapping
from typing import Any

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from beanie.exceptions import (
    ExternalError,
    MalformedQueryError,
    QueryStoreUnavailableError,
)
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDER_QUERY = {"collection": "orders", "pipeline": []}
DOWN = ServerSelectionTimeoutError("the database is down")
BUG = TypeError("a bug in the backing")


class Backing:
    """In-memory backing that can fail globally or per operation."""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        load_error: Exception | None = None,
        save_error: Exception | None = None,
        delete_error: Exception | None = None,
    ) -> None:
        self.error = error
        self.load_error = load_error
        self.save_error = save_error
        self.delete_error = delete_error
        self.items: dict[tuple[str | None, str], dict[str, Any]] = {}

    def _maybe(self, specific: Exception | None) -> None:
        failure = specific if specific is not None else self.error
        if failure is not None:
            raise failure

    async def load(self) -> list[dict[str, Any]]:
        self._maybe(self.load_error)
        return [
            {"name": name, "ref": f"{owner}:{name}", **item}
            for (owner, name), item in self.items.items()
        ]

    async def save(self, name: str, item: Mapping[str, Any]) -> str:
        self._maybe(self.save_error)
        self.items[item["owner"], name] = dict(item)
        return f"{item['owner']}:{name}"

    async def delete(self, ref: str) -> None:
        self._maybe(self.delete_error)
        for key in list(self.items):
            if f"{key[0]}:{key[1]}" == ref:
                del self.items[key]


async def stored(backing: Backing) -> QueryStore:
    store = QueryStore(backing=backing)
    await store.asave(
        "existing", ORDER_QUERY, user="ann_id", on=ALL_COLLECTIONS
    )
    return store


def test_the_unavailable_error_is_external_and_not_a_malformed_query_error() -> (
    None
):
    assert issubclass(QueryStoreUnavailableError, ExternalError)
    assert not issubclass(QueryStoreUnavailableError, MalformedQueryError)


async def test_a_save_that_the_database_refuses_is_unavailable() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.save_error = DOWN
    with pytest.raises(QueryStoreUnavailableError) as caught:
        await store.asave(
            "fresh", ORDER_QUERY, user="ann_id", on=ALL_COLLECTIONS
        )
    assert "'fresh' could not be saved" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "write the service collection" in caught.value.beanie_hint
    assert caught.value.__cause__ is DOWN
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["existing"]


async def test_a_delete_that_the_database_refuses_is_unavailable() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.delete_error = DOWN
    with pytest.raises(QueryStoreUnavailableError) as caught:
        await store.adelete("existing", user="ann_id", on=ALL_COLLECTIONS)
    assert "'existing' could not be removed" in str(caught.value)
    assert caught.value.beanie_hint == "The database may be unreachable."
    assert caught.value.__cause__ is DOWN
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["existing"]


async def test_the_read_before_a_save_does_not_hide_a_failure() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.load_error = DOWN
    with pytest.raises(
        QueryStoreUnavailableError, match="'fresh' could not be saved"
    ) as caught:
        await store.asave(
            "fresh", ORDER_QUERY, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert "read the service collection" in caught.value.beanie_hint
    assert caught.value.__cause__ is DOWN


async def test_the_read_before_a_delete_does_not_hide_a_failure() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.load_error = DOWN
    with pytest.raises(
        QueryStoreUnavailableError, match="'existing' could not be removed"
    ) as caught:
        await store.adelete("existing", user="ann_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "read the service collection" in caught.value.beanie_hint
    assert caught.value.__cause__ is DOWN


async def test_reading_still_keeps_what_was_known(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backing = Backing()
    store = await stored(backing)
    backing.error = DOWN
    with caplog.at_level(logging.WARNING, logger="beanie.platform.explore"):
        await store.refresh(max_age=0)
    assert store.last_error == "ServerSelectionTimeoutError"
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["existing"]
    assert "the database is down" in caplog.text


async def test_a_type_error_of_save_is_not_hidden() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.save_error = BUG
    with pytest.raises(TypeError) as caught:
        await store.asave(
            "fresh", ORDER_QUERY, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value is BUG


async def test_a_type_error_of_delete_is_not_hidden() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.delete_error = BUG
    with pytest.raises(TypeError) as caught:
        await store.adelete("existing", user="ann_id", on=ALL_COLLECTIONS)
    assert caught.value is BUG


async def test_a_type_error_of_load_is_not_hidden() -> None:
    backing = Backing()
    store = await stored(backing)
    backing.load_error = BUG
    with pytest.raises(TypeError) as caught:
        await store.refresh(max_age=0)
    assert caught.value is BUG
