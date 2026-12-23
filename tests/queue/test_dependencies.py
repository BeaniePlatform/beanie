"""Task dependencies: DIRECT, ALL_OF, ANY_OF, and combined dependency fields."""

import pytest
from pydantic import Field

from beanie.fields import Link
from beanie.queue import DependencyType, Task
from tests.support.database import init

pytestmark = pytest.mark.feature


class DownloadJob(Task):
    url: str


class ParseJob(Task):
    label: str
    source: Link[DownloadJob] | None = Field(
        default=None,
        json_schema_extra={"dependency_type": DependencyType.DIRECT},
    )


class BundleJob(Task):
    label: str
    sources: list[Link[DownloadJob]] = Field(
        default_factory=list,
        json_schema_extra={"dependency_type": DependencyType.ALL_OF},
    )


class FallbackJob(Task):
    label: str
    mirrors: list[Link[DownloadJob]] = Field(
        default_factory=list,
        json_schema_extra={"dependency_type": DependencyType.ANY_OF},
    )


class PublishJob(Task):
    label: str
    primary: Link[DownloadJob] | None = Field(
        default=None,
        json_schema_extra={"dependency_type": DependencyType.DIRECT},
    )
    extras: list[Link[DownloadJob]] = Field(
        default_factory=list,
        json_schema_extra={"dependency_type": DependencyType.ANY_OF},
    )


async def test_direct_dependency_waits_until_linked_task_finishes():
    async with init(DownloadJob, ParseJob):
        download = DownloadJob(url="https://example.com/a.csv")
        await download.push()
        await ParseJob(label="parse-a", source=download).push()
        assert await ParseJob.pop() is None
        await download.finish()
        job = await ParseJob.pop()
        assert job is not None
        assert job.label == "parse-a"


async def test_direct_dependency_with_none_is_immediately_free():
    async with init(DownloadJob, ParseJob):
        await ParseJob(label="standalone").push()
        job = await ParseJob.pop()
        assert job is not None
        assert job.label == "standalone"


async def test_direct_dependency_stays_blocked_when_dependency_fails():
    async with init(DownloadJob, ParseJob):
        download = DownloadJob(url="https://example.com/broken.csv")
        await download.push()
        await ParseJob(label="blocked", source=download).push()
        await download.fail()
        assert await ParseJob.pop() is None


async def test_all_of_waits_for_every_linked_task():
    async with init(DownloadJob, BundleJob):
        first = DownloadJob(url="https://example.com/1.csv")
        second = DownloadJob(url="https://example.com/2.csv")
        await first.push()
        await second.push()
        await BundleJob(label="bundle", sources=[first, second]).push()
        assert await BundleJob.pop() is None
        await first.finish()
        assert await BundleJob.pop() is None
        await second.finish()
        job = await BundleJob.pop()
        assert job is not None
        assert job.label == "bundle"


async def test_all_of_with_empty_list_is_immediately_free():
    async with init(DownloadJob, BundleJob):
        await BundleJob(label="empty-bundle").push()
        job = await BundleJob.pop()
        assert job is not None
        assert job.label == "empty-bundle"


async def test_all_of_stays_blocked_when_one_dependency_fails():
    async with init(DownloadJob, BundleJob):
        first = DownloadJob(url="https://example.com/ok.csv")
        second = DownloadJob(url="https://example.com/fail.csv")
        await first.push()
        await second.push()
        await BundleJob(label="stuck", sources=[first, second]).push()
        await first.finish()
        await second.fail()
        assert await BundleJob.pop() is None


async def test_any_of_unblocks_when_one_linked_task_finishes():
    async with init(DownloadJob, FallbackJob):
        first = DownloadJob(url="https://mirror-1.example.com/data")
        second = DownloadJob(url="https://mirror-2.example.com/data")
        await first.push()
        await second.push()
        await FallbackJob(label="fallback", mirrors=[first, second]).push()
        assert await FallbackJob.pop() is None
        await first.fail()
        assert await FallbackJob.pop() is None
        await second.finish()
        job = await FallbackJob.pop()
        assert job is not None
        assert job.label == "fallback"


async def test_any_of_with_empty_list_is_immediately_free():
    async with init(DownloadJob, FallbackJob):
        await FallbackJob(label="no-mirrors").push()
        job = await FallbackJob.pop()
        assert job is not None
        assert job.label == "no-mirrors"


async def test_multiple_dependency_fields_must_all_be_satisfied():
    async with init(DownloadJob, PublishJob):
        primary = DownloadJob(url="https://example.com/primary")
        extra_one = DownloadJob(url="https://example.com/extra-1")
        extra_two = DownloadJob(url="https://example.com/extra-2")
        await primary.push()
        await extra_one.push()
        await extra_two.push()
        await PublishJob(
            label="release",
            primary=primary,
            extras=[extra_one, extra_two],
        ).push()
        assert await PublishJob.pop() is None
        await primary.finish()
        assert await PublishJob.pop() is None
        await extra_two.finish()
        job = await PublishJob.pop()
        assert job is not None
        assert job.label == "release"
