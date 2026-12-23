"""A cache backend that fails while a write clears it must not look like a
failed write (docs odm/cache.md "A write through Beanie clears the cache"):
the write stays, the call returns normally, one warning goes to the log. When
the write itself failed, its own error is the one that comes out, with a note
about the cache."""

import logging
from typing import Any

import pytest
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.cache import CacheBackend, CacheRead
from beanie.exceptions import CacheBackendError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Down(Exception):
    """What a broken network backend raises."""


class FlakyBackend(CacheBackend):
    """A backend of the user: it never stores, and clearing it fails while
    `fail` is on."""

    def __init__(self, error: Exception | None = None) -> None:
        self.fail = False
        self.error = error or Down("the cache server went away")

    async def get(self, scope: str, key: str) -> CacheRead:
        return CacheRead(None, 0)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        return None

    async def invalidate(self, scope: str) -> None:
        if self.fail:
            raise self.error


thing_backend = FlakyBackend()
own_backend = FlakyBackend(
    CacheBackendError("my own backend error", hint="my hint")
)
unique_backend = FlakyBackend()


class Thing(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = thing_backend


class Owned(Document):
    name: str = ""

    class Settings:
        use_cache = True
        cache_backend = own_backend


class Unique(Document):
    code: str

    class Settings:
        use_cache = True
        cache_backend = unique_backend
        indexes = [IndexModel([("code", 1)], unique=True)]


def warnings_of_the_cache(caplog) -> list[tuple[str, str]]:
    return [
        (record.name, record.getMessage())
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name.startswith("beanie")
    ]


@pytest.fixture(autouse=True)
def backends_work_at_the_end():
    yield
    for backend in (thing_backend, own_backend, unique_backend):
        backend.fail = False


async def insert_one(model: type[Document]) -> None:
    await model.model_validate({"name": "a"}).insert()


async def commit_bulk(model: type[Document]) -> None:
    async with BulkWriter() as writer:
        await model.insert_one(
            model.model_validate({"name": "b"}), bulk_writer=writer
        )


@pytest.mark.parametrize("write", [insert_one, commit_bulk])
async def test_a_write_whose_clearing_fails_returns_and_warns_once(
    write, caplog
):
    async with init(Thing) as thrown:
        thing_backend.fail = True
        with caplog.at_level(logging.WARNING, logger="beanie"):
            await write(Thing)

        thing_backend.fail = False
        assert await Thing.find(ignore_cache=True).count() == 1
        assert warnings_of_the_cache(caplog) == [
            (
                "beanie._odm.cache",
                f"The cache backend failed to invalidate '{thrown.name}.Thing' "
                "(Down: the cache server went away). The write was applied "
                "and is not undone.",
            )
        ]


async def test_an_error_of_beanie_from_a_backend_only_warns_after_a_write(
    caplog,
):
    async with init(Owned):
        own_backend.fail = True
        with caplog.at_level(logging.WARNING, logger="beanie"):
            owned = await Owned(name="a").insert()

        assert owned.id is not None
        assert warnings_of_the_cache(caplog) == [
            (
                "beanie._odm.cache",
                "my own backend error The write was applied and is not "
                "undone.",
            )
        ]


async def test_every_kind_of_write_returns_when_the_backend_fails():
    async with init(Thing):
        thing_backend.fail = True
        thing = await Thing(name="e").insert()
        thing.name = "f"
        await thing.save()
        await thing.set({Thing.name: "g"})
        await Thing.find_one(Thing.id == thing.id).update(
            {"$set": {"name": "h"}}
        )
        await Thing.insert_many([Thing(name="i"), Thing(name="j")])
        await thing.delete()
        await Thing.find(Thing.name == "i").delete()

        thing_backend.fail = False
        assert await Thing.find_all(ignore_cache=True).count() == 1


async def test_a_write_inside_an_unrelated_except_block_also_returns():
    async with init(Thing):
        thing_backend.fail = True
        try:
            raise ValueError("unrelated")
        except ValueError:
            thing = await Thing(name="c").insert()

        assert thing.id is not None


async def test_a_failed_write_keeps_its_own_error_and_warns_without_saying_applied(
    caplog,
):
    async with init(Unique) as thrown:
        await Unique(code="x").insert()
        unique_backend.fail = True
        with (
            caplog.at_level(logging.WARNING, logger="beanie"),
            pytest.raises(DuplicateKeyError) as caught,
        ):
            await Unique(code="x").insert()

        note = (
            f"The cache backend failed to invalidate '{thrown.name}.Unique' "
            "(Down: the cache server went away)."
        )
        assert caught.value.__notes__ == [note]
        assert [text for _, text in warnings_of_the_cache(caplog)] == [note]
