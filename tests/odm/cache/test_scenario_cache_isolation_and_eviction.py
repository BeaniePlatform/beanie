"""Scenario tests for multi-database query cache isolation, LRU eviction,
query-level update/delete invalidation, and TTL expiration
(odm-core.md ODM-44, ODM-45)."""

import asyncio
from datetime import timedelta

import pytest

from beanie import Database, Document
from beanie.operators import Set
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario


class MultiTenant(Document):
    label: str

    class Settings:
        use_cache = True
        cache_expiration_time = timedelta(seconds=30)
        cache_capacity = 10


class CachedMetric(Document):
    name: str
    value: int

    class Settings:
        use_cache = True
        cache_expiration_time = timedelta(seconds=1)
        cache_capacity = 2


async def test_query_cache_is_isolated_per_database() -> None:
    async with (
        scratch_database("odm_cache_a") as db_a,
        scratch_database("odm_cache_b") as db_b,
    ):
        await init_on(db_a, MultiTenant, databases={"tenant_b": db_b})

        async with Database(db_a):
            await MultiTenant(label="A").insert()
        async with Database(db_b):
            await MultiTenant(label="B").insert()

        async with Database(db_a):
            rows_a = await MultiTenant.find_all().to_list()
            assert [row.label for row in rows_a] == ["A"]

        async with Database(db_b):
            rows_b = await MultiTenant.find_all().to_list()
            assert [row.label for row in rows_b] == ["B"]

        await db_b[MultiTenant.beanie_model.collection_name].insert_one(
            {"label": "B-raw"}
        )

        async with Database(db_a):
            await MultiTenant(label="A-second").insert()
            updated_a = await MultiTenant.find_all().sort("label").to_list()
            assert [row.label for row in updated_a] == ["A", "A-second"]

        async with Database(db_b):
            still_cached_b = await MultiTenant.find_all().to_list()
            assert [row.label for row in still_cached_b] == ["B"]


async def test_cache_lru_eviction_query_invalidation_and_ttl_expiration() -> (
    None
):
    async with scratch_database("odm_cache_lru") as database:
        await init_on(database, CachedMetric)
        await CachedMetric.insert_many(
            [
                CachedMetric(name="alpha", value=1),
                CachedMetric(name="beta", value=2),
                CachedMetric(name="gamma", value=3),
            ]
        )

        assert (
            await CachedMetric.find(CachedMetric.name == "alpha").to_list()
        )[0].value == 1
        assert (
            await CachedMetric.find(CachedMetric.name == "beta").to_list()
        )[0].value == 2
        assert (
            await CachedMetric.find(CachedMetric.name == "gamma").to_list()
        )[0].value == 3

        raw = CachedMetric.get_pymongo_collection()
        await raw.update_one({"name": "alpha"}, {"$set": {"value": 100}})
        await raw.update_one({"name": "gamma"}, {"$set": {"value": 300}})

        # alpha was evicted by capacity=2 (beta and gamma remain), so alpha hits DB
        refreshed_alpha = await CachedMetric.find(
            CachedMetric.name == "alpha"
        ).to_list()
        assert refreshed_alpha[0].value == 100
        # gamma was still cached
        cached_gamma = await CachedMetric.find(
            CachedMetric.name == "gamma"
        ).to_list()
        assert cached_gamma[0].value == 3

        # Query-level update invalidates cache immediately
        await CachedMetric.find(CachedMetric.name == "beta").update(
            Set({CachedMetric.value: 9})
        )
        updated_beta = await CachedMetric.find(
            CachedMetric.name == "beta"
        ).to_list()
        assert updated_beta[0].value == 9

        # Query-level delete invalidates cache immediately
        await CachedMetric.find(CachedMetric.name == "gamma").delete()
        deleted_gamma = await CachedMetric.find(
            CachedMetric.name == "gamma"
        ).to_list()
        assert deleted_gamma == []

        # Populate cache, write raw bypassing ODM, wait past TTL (1s)
        before_raw = await CachedMetric.find_all().sort("name").to_list()
        assert [row.name for row in before_raw] == ["alpha", "beta"]

        await raw.insert_one({"name": "delta", "value": 4})
        still_cached = await CachedMetric.find_all().sort("name").to_list()
        assert [row.name for row in still_cached] == ["alpha", "beta"]

        await asyncio.sleep(1.15)
        after_ttl = await CachedMetric.find_all().sort("name").to_list()
        assert [row.name for row in after_ttl] == ["alpha", "beta", "delta"]
