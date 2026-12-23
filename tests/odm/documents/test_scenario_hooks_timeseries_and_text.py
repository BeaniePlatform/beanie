"""Scenario tests for lifecycle hooks, time-series collections, and text
search indexes (odm-core.md ODM-09, ODM-13, ODM-14)."""

from datetime import UTC, datetime, timedelta

import pytest
from pymongo import TEXT, IndexModel

from beanie import Document
from beanie.actions import (
    After,
    Insert,
    after_event,
    before_event,
    before_field_change,
)
from beanie.operators import Text
from beanie.settings import Granularity, TimeSeriesConfig
from tests.support.database import init

pytestmark = pytest.mark.scenario


class SensorReading(Document):
    ts: datetime
    sensor: str
    value: float

    class Settings:
        timeseries = TimeSeriesConfig(
            time_field="ts",
            meta_field="sensor",
            granularity=Granularity.MINUTES,
        )


class Article(Document):
    title: str
    body: str

    class Settings:
        indexes = [IndexModel([("body", TEXT)])]


async def test_lifecycle_hooks_order_skip_actions_and_before_field_change():
    recorded: list[str] = []

    class BasePost(Document):
        title: str
        status: str = "draft"

        class Settings:
            use_state_management = True

        @before_event(Insert)
        def base_before_sync(self) -> None:
            recorded.append("base_before_sync")

        @after_event(Insert)
        async def base_after_async(self) -> None:
            recorded.append("base_after_async")

    class Post(BasePost):
        @before_event(Insert)
        async def child_before_async(self) -> None:
            recorded.append("child_before_async")

        @after_event(Insert)
        def child_after_sync(self) -> None:
            recorded.append("child_after_sync")

        @before_field_change("status")
        def record_status_change(self) -> None:
            recorded.append(f"status:{self.status}")

    async with init(Post):
        first = await Post(title="First").insert()
        assert recorded == [
            "base_before_sync",
            "child_before_async",
            "status:draft",
            "base_after_async",
            "child_after_sync",
        ]

        recorded.clear()
        await Post(title="Skipped").insert(
            skip_actions=[After, "base_before_sync", "record_status_change"]
        )
        assert recorded == ["child_before_async"]

        recorded.clear()
        first.title = "Renamed"
        await first.save_changes()
        assert recorded == []

        first.status = "published"
        await first.save_changes()
        assert recorded == ["status:published"]

        reloaded = await Post.get(first.id)
        assert reloaded is not None
        assert reloaded.title == "Renamed"
        assert reloaded.status == "published"


async def test_timeseries_collection_init_insert_and_range_query():
    base_time = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    async with init(SensorReading):
        database = SensorReading.get_pymongo_database()
        collections = await (await database.list_collections()).to_list()
        by_name = {entry["name"]: entry for entry in collections}
        assert (
            by_name[SensorReading.beanie_model.collection_name]["type"]
            == "timeseries"
        )

        await SensorReading(ts=base_time, sensor="north", value=10.5).insert()
        await SensorReading.insert_many(
            [
                SensorReading(
                    ts=base_time + timedelta(minutes=5),
                    sensor="north",
                    value=12.0,
                ),
                SensorReading(
                    ts=base_time + timedelta(minutes=10),
                    sensor="south",
                    value=22.0,
                ),
            ]
        )

        matched = await SensorReading.find(
            SensorReading.ts >= base_time + timedelta(minutes=1),
            SensorReading.sensor == "north",
        ).to_list()
        assert len(matched) == 1
        assert matched[0].sensor == "north"
        assert matched[0].value == 12.0


async def test_text_index_search_returns_matching_articles():
    async with init(Article):
        await Article.insert_many(
            [
                Article(
                    title="Mongo Guide",
                    body="Using mongodb indexes for fast document queries.",
                ),
                Article(
                    title="Beanie Overview",
                    body="Async ODM built on mongodb and pydantic.",
                ),
                Article(
                    title="Cooking Notes",
                    body="Fresh basil and tomatoes for summer pasta.",
                ),
            ]
        )

        matched = await Article.find(Text("mongodb")).sort("title").to_list()
        assert [article.title for article in matched] == [
            "Beanie Overview",
            "Mongo Guide",
        ]
