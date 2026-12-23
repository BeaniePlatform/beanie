"""The `$lookup` stages that `fetch_links=True` sends, read from the real
aggregate command through a command listener."""

import json

import pytest
from pydantic import Field
from pymongo import monitoring

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Target(Document):
    size: int = 0


class Host(Document):
    one: Link[Target]
    aliased: Link[Target] | None = Field(default=None, alias="al")


class PipelineRecorder(monitoring.CommandListener):
    def __init__(self):
        self.pipelines = []

    def started(self, event):
        if event.command_name == "aggregate":
            self.pipelines.append(list(event.command["pipeline"]))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


recorder = PipelineRecorder()
monitoring.register(recorder)


@pytest.fixture
async def stored():
    async with init(Target, Host):
        target = await Target(size=1).insert()
        await Host(one=target, aliased=target).insert()
        recorder.pipelines.clear()
        yield


async def test_a_depth_of_zero_opens_nothing(stored):
    hosts = await Host.find(fetch_links=True, nesting_depth=0).to_list()
    assert len(hosts) == 1
    assert hosts[0].one.__class__.__name__ == "Link"
    assert "$lookup" not in json.dumps(recorder.pipelines, default=str)


async def test_an_alias_is_the_stored_key_in_every_stage(stored):
    await Host.find(
        fetch_links=True, nesting_depths_per_field={"one": 0}
    ).to_list()
    text = json.dumps(recorder.pipelines, default=str)
    assert '"al.$id"' in text
    assert "_link_al" in text
    assert "aliased" not in text
