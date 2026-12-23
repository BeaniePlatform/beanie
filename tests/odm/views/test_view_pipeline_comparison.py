"""Feature tests for view pipeline comparison: BSON key-order sensitivity in
$project/$group, equivalent stage spellings ($set/$addFields and
$replaceWith/$replaceRoot), and database codec_options propagation."""

import datetime as dt
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie.documents import ViewChange
from beanie.exceptions import ViewChangedError
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature

RECORDED_AT = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)


class Metric(Document):
    label: str = ""
    score: int = 0
    weight: int = 0


def make_projected_view(view_name: str, *fields: str) -> type[View]:
    class ProjectedMetricView(View):
        score: int = 0
        weight: int = 0

        class Settings:
            name = view_name
            source = Metric
            pipeline = [{"$project": {field: 1 for field in fields}}]

    return ProjectedMetricView


def make_grouped_view(view_name: str, *fields: str) -> type[View]:
    group_stage: dict[str, Any] = {"_id": "$label"}
    for field in fields:
        group_stage[field] = {"$sum": f"${field}"}

    class GroupedMetricView(View):
        score: int = 0
        weight: int = 0

        class Settings:
            name = view_name
            source = Metric
            pipeline = [{"$group": group_stage}]

    return GroupedMetricView


def make_stage_view(
    view_name: str, stages: list[dict[str, Any]]
) -> type[View]:
    class StageMetricView(View):
        label: str = ""
        score: int = 0

        class Settings:
            name = view_name
            source = Metric
            pipeline = stages

    return StageMetricView


class Reading(Document):
    reading_id: uuid.UUID
    recorded_at: dt.datetime


class WantedReadingView(View):
    reading_id: uuid.UUID

    class Settings:
        name = "wanted_readings_view"
        source = Reading
        pipeline = [
            {
                "$match": {
                    "reading_id": uuid.UUID(int=5),
                    "recorded_at": {"$gte": RECORDED_AT},
                }
            }
        ]


@asynccontextmanager
async def _standard_codec_database() -> AsyncIterator[AsyncDatabase[Any]]:
    name = unique_database_name("view_codec")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), uuidRepresentation="standard", tz_aware=True
    )
    try:
        yield client[name]
    finally:
        await client.drop_database(name)
        await client.close()


async def test_same_project_key_order_is_not_a_change() -> None:
    async with scratch_database("view_order_same") as database:
        await init_on(
            database,
            Metric,
            make_projected_view("metric_order_view", "score", "weight"),
        )
        await init_on(
            database,
            Metric,
            make_projected_view("metric_order_view", "score", "weight"),
        )


async def test_different_project_key_order_raises_view_changed_error() -> None:
    async with scratch_database("view_order_proj") as database:
        await init_on(
            database,
            Metric,
            make_projected_view("metric_proj_view", "score", "weight"),
        )
        with pytest.raises(ViewChangedError) as caught:
            await init_on(
                database,
                Metric,
                make_projected_view("metric_proj_view", "weight", "score"),
            )

        assert "pipeline" in str(caught.value)
        assert "on_view_change" in str(caught.value)
        assert caught.value.beanie_hint


async def test_different_group_key_order_raises_view_changed_error() -> None:
    async with scratch_database("view_order_grp") as database:
        await init_on(
            database,
            Metric,
            make_grouped_view("metric_group_view", "score", "weight"),
        )
        with pytest.raises(ViewChangedError) as caught:
            await init_on(
                database,
                Metric,
                make_grouped_view("metric_group_view", "weight", "score"),
            )

        assert "pipeline" in str(caught.value)
        assert "on_view_change" in str(caught.value)
        assert caught.value.beanie_hint


async def test_recreate_rebuilds_view_with_new_key_order() -> None:
    view_name = "metric_recreate_order_view"
    async with scratch_database("view_order_rec") as database:
        await init_on(
            database,
            Metric,
            make_projected_view(view_name, "score", "weight"),
        )
        await init_on(
            database,
            Metric,
            make_projected_view(view_name, "weight", "score"),
            on_view_change=ViewChange.RECREATE,
        )

        stored = await (
            await database.list_collections(filter={"name": view_name})
        ).to_list()
        assert list(stored[0]["options"]["pipeline"][0]["$project"]) == [
            "weight",
            "score",
        ]


async def test_warn_logs_key_order_change(
    caplog: pytest.LogCaptureFixture,
) -> None:
    view_name = "metric_warn_order_view"
    async with scratch_database("view_order_warn") as database:
        await init_on(
            database,
            Metric,
            make_projected_view(view_name, "score", "weight"),
        )
        with caplog.at_level(logging.WARNING):
            await init_on(
                database,
                Metric,
                make_projected_view(view_name, "weight", "score"),
                on_view_change=ViewChange.WARN,
            )

        assert any("pipeline" in record.message for record in caplog.records)
        stored = await (
            await database.list_collections(filter={"name": view_name})
        ).to_list()
        assert list(stored[0]["options"]["pipeline"][0]["$project"]) == [
            "score",
            "weight",
        ]


async def test_set_and_add_fields_stages_are_equivalent() -> None:
    view_name = "metric_set_equiv_view"
    async with scratch_database("view_set_equiv") as database:
        with_set = make_stage_view(view_name, [{"$set": {"score": 10}}])
        with_add_fields = make_stage_view(
            view_name, [{"$addFields": {"score": 10}}]
        )

        await init_on(database, Metric, with_set)
        await init_on(database, Metric, with_add_fields)
        await init_on(database, Metric, with_set)


async def test_replace_with_and_replace_root_stages_are_equivalent() -> None:
    view_name = "metric_replace_equiv_view"
    async with scratch_database("view_repl_equiv") as database:
        with_replace_with = make_stage_view(
            view_name,
            [{"$replaceWith": {"label": "$label", "score": "$score"}}],
        )
        with_replace_root = make_stage_view(
            view_name,
            [
                {
                    "$replaceRoot": {
                        "newRoot": {"label": "$label", "score": "$score"}
                    }
                }
            ],
        )

        await init_on(database, Metric, with_replace_with)
        await init_on(database, Metric, with_replace_root)
        await init_on(database, Metric, with_replace_with)


async def test_codec_options_used_when_creating_and_comparing_view() -> None:
    async with _standard_codec_database() as database:
        await init_on(database, Reading, WantedReadingView)
        await Reading(
            reading_id=uuid.UUID(int=5), recorded_at=RECORDED_AT
        ).insert()
        await Reading(
            reading_id=uuid.UUID(int=6), recorded_at=RECORDED_AT
        ).insert()

        await init_on(database, Reading, WantedReadingView)

        rows = await WantedReadingView.find().to_list()
        assert [row.reading_id for row in rows] == [uuid.UUID(int=5)]


async def test_codec_options_detects_changed_uuid_in_pipeline() -> None:
    async with _standard_codec_database() as database:
        await init_on(database, Reading, WantedReadingView)

        class ChangedReadingView(View):
            reading_id: uuid.UUID

            class Settings:
                name = "wanted_readings_view"
                source = Reading
                pipeline = [
                    {
                        "$match": {
                            "reading_id": uuid.UUID(int=6),
                            "recorded_at": {"$gte": RECORDED_AT},
                        }
                    }
                ]

        with pytest.raises(
            ViewChangedError, match="not as declared"
        ) as caught:
            await init_on(database, Reading, ChangedReadingView)

        assert caught.value.beanie_hint
