"""What Beanie does with a backend of your own (docs odm/cache.md "Another
place for the cache"): a backend with the three methods works, one with all
five members works without a base class, `bind_codec_options` is called and
`close` never."""

import datetime as dt
from typing import Any

import pytest
from bson.codec_options import CodecOptions

from beanie import Document
from beanie.cache import CacheBackend, CacheRead
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.feature


class MinimalBackend(CacheBackend):
    """Only the three methods: the two other members have a default."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Any] = {}
        self.versions: dict[str, int] = {}

    async def get(self, scope: str, key: str) -> CacheRead:
        version = self.versions.get(scope, 0)
        return CacheRead(self.rows.get((scope, key)), version)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        if version == self.versions.get(scope, 0):
            self.rows[scope, key] = value

    async def invalidate(self, scope: str) -> None:
        self.versions[scope] = self.versions.get(scope, 0) + 1
        for entry in [e for e in self.rows if e[0] == scope]:
            del self.rows[entry]


class RecordingBackend(MinimalBackend):
    """Wants the BSON options and counts the calls of `close`."""

    def __init__(self) -> None:
        super().__init__()
        self.told: list[tuple[str, bool]] = []
        self.closes = 0

    def bind_codec_options(self, scope: str, options: CodecOptions) -> None:
        self.told.append((scope, options.tz_aware))

    async def close(self) -> None:
        self.closes += 1


minimal = MinimalBackend()
recording = RecordingBackend()


class Item(Document):
    at: dt.datetime

    class Settings:
        use_cache = True
        cache_backend = minimal


class Stamp(Document):
    at: dt.datetime

    class Settings:
        use_cache = True
        cache_backend = recording


class Duck:
    async def get(self, scope: str, key: str) -> CacheRead:
        return CacheRead(None, 0)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        return None

    async def invalidate(self, scope: str) -> None:
        return None

    def bind_codec_options(self, scope: str, options: CodecOptions) -> None:
        return None

    async def close(self) -> None:
        return None


class Duckling(Document):
    name: str

    class Settings:
        use_cache = True
        cache_backend = Duck()


async def test_a_backend_with_only_the_three_methods_caches_and_is_cleared():
    async with init(Item):
        await Item(at=dt.datetime(2025, 1, 2)).insert()

        first = await Item.find_all().to_list()
        await Item.get_pymongo_collection().delete_many({})
        assert await Item.find_all().to_list() == first
        assert len(minimal.rows) == 1

        await Item.delete_all()
        assert minimal.rows == {}
        assert await Item.find_all().to_list() == []


async def test_the_two_optional_members_have_a_default_that_does_nothing():
    assert MinimalBackend().bind_codec_options("s", CodecOptions()) is None
    assert await MinimalBackend().close() is None


async def test_a_backend_is_told_the_codec_options_on_every_use_and_never_closed():
    async with init_with_client_options(
        Stamp, client_options={"tz_aware": "true"}
    ) as thrown:
        await Stamp(at=dt.datetime(2025, 1, 2, tzinfo=dt.UTC)).insert()
        await Stamp.find_all().to_list()
        after_one = len(recording.told)
        await Stamp.find_all().to_list()

        assert recording.told[0] == (f"{thrown.name}.Stamp", True)
        assert len(recording.told) > after_one > 0
    assert recording.closes == 0


async def test_a_class_with_all_five_members_is_accepted_without_a_base_class():
    async with init(Duckling):
        await Duckling(name="d").insert()

        found = await Duckling.find_all().to_list()

    assert [d.name for d in found] == ["d"]
    assert isinstance(Duckling.Settings.cache_backend, CacheBackend)
