"""The story of the custom backend of docs odm/cache.md "Another place for the
cache": the `DictCache` of the page, used the way the page says."""

import copy
import uuid
from typing import Any

import pytest

from beanie import Document
from beanie.cache import CacheBackend, CacheRead
from tests.support.database import init

pytestmark = pytest.mark.scenario


class DictCache(CacheBackend):
    def __init__(self):
        self.data = {}
        self.versions = {}

    async def get(self, scope: str, key: str) -> CacheRead:
        version = self.versions.get(scope, "0")
        stored = self.data.get((scope, key))
        if stored is None or stored[0] != version:
            return CacheRead(None, version)
        return CacheRead(copy.deepcopy(stored[1]), version)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        self.data[scope, key] = (version, copy.deepcopy(value))

    async def invalidate(self, scope: str) -> None:
        self.versions[scope] = uuid.uuid4().hex


class Country(Document):
    code: str

    class Settings:
        use_cache = True
        cache_backend = DictCache()


async def test_the_dict_cache_of_the_page_is_used_for_hits_misses_and_clearing():
    async with init(Country):
        await Country(code="CR").insert()
        assert [c.code for c in await Country.find_all().to_list()] == ["CR"]

        await Country(code="NO").insert()
        assert len(await Country.find_all().to_list()) == 2

        await Country.get_pymongo_collection().insert_one({"code": "raw"})
        assert len(await Country.find_all().to_list()) == 2

        await Country.clear_cache()

        assert len(await Country.find_all().to_list()) == 3
