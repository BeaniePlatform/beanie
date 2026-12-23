"""Scenario: multi-stage task pipeline with priorities, dependencies, and schedule."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import Field

from beanie.fields import Link
from beanie.queue import (
    DependencyType,
    Priority,
    ScheduledTask,
    State,
    Task,
    Worker,
)
from tests.support.database import init

pytestmark = pytest.mark.scenario


class FetchFeed(Task):
    feed_url: str
    fetched: bool = False

    async def run(self) -> None:
        self.fetched = True
        await self.save()


class ExtractItems(Task):
    batch: str
    feed: Link[FetchFeed] | None = Field(
        default=None,
        json_schema_extra={"dependency_type": DependencyType.DIRECT},
    )
    extracted: bool = False

    async def run(self) -> None:
        self.extracted = True
        await self.save()


class BuildDigest(Task):
    edition: str
    extracts: list[Link[ExtractItems]] = Field(
        default_factory=list,
        json_schema_extra={"dependency_type": DependencyType.ALL_OF},
    )
    published: bool = False

    async def run(self) -> None:
        self.published = True
        await self.save()


class SweepTemp(ScheduledTask):
    bucket: str
    swept: bool = False

    async def run(self) -> None:
        self.swept = True
        await self.save()


async def test_worker_executes_dependency_pipeline_and_repeating_schedule():
    async with init(FetchFeed, ExtractItems, BuildDigest, SweepTemp):
        feed_one = FetchFeed(
            feed_url="https://news.example.com/a", priority=Priority.HIGH
        )
        feed_two = FetchFeed(
            feed_url="https://news.example.com/b", priority=Priority.LOW
        )
        await feed_one.push()
        await feed_two.push()

        extract_one = ExtractItems(batch="a", feed=feed_one)
        extract_two = ExtractItems(batch="b", feed=feed_two)
        await extract_one.push()
        await extract_two.push()

        digest = BuildDigest(
            edition="morning", extracts=[extract_one, extract_two]
        )
        await digest.push()

        sweep = SweepTemp(
            bucket="tmp",
            run_at=datetime.now(UTC) - timedelta(seconds=5),
            interval=300,
        )
        await sweep.push()

        worker = Worker(
            task_classes=[FetchFeed, ExtractItems, BuildDigest, SweepTemp],
            sleep_time=0.01,
        )
        runner = asyncio.create_task(worker.start())

        for _ in range(200):
            stored_digest = await BuildDigest.get(digest.id)
            stored_sweep = await SweepTemp.get(sweep.id)
            if (
                stored_digest is not None
                and stored_sweep is not None
                and stored_digest.state == State.FINISHED
                and stored_sweep.state == State.FINISHED
            ):
                break
            await asyncio.sleep(0.05)

        worker.stop()
        await asyncio.wait_for(runner, timeout=5)

        final_digest = await BuildDigest.get(digest.id)
        final_sweep = await SweepTemp.get(sweep.id)
        assert final_digest is not None
        assert final_digest.state == State.FINISHED
        assert final_digest.published is True
        assert final_sweep is not None
        assert final_sweep.state == State.FINISHED
        assert final_sweep.swept is True

        next_sweeps = await SweepTemp.find(
            {"state": State.CREATED.value}
        ).to_list()
        assert len(next_sweeps) == 1
        assert next_sweeps[0].bucket == "tmp"
