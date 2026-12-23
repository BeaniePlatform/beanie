"""A facet branch of a Frame works with the settings of the Frame it comes from
(docs/frame/analysis.md "Analysis: buckets, pivot, windows,
statistics", docs/frame/join.md "Links"): `links=False`, a link already opened by `find(fetch_links=True)`, a
link opened by an earlier step, and the choice about soft deleted link targets."""

import json

import pytest

from beanie import Document
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class City(Document):
    name: str


class Order(Document):
    total: int
    city: Link[City]


class Rank(Document):
    name: str
    rank: int = 0

    class Settings:
        use_soft_delete = True


class Stamp(Document):
    code: int = 0

    class Settings:
        use_soft_delete = True


class Folder(Document):
    stamp: Link[Stamp] | None = None


@pytest.fixture
async def database():
    async with init(City, Order, Rank, Stamp, Folder) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def lookups(pipeline):
    found = []
    for stage in pipeline:
        if "$lookup" in stage:
            found.append(stage)
        if "$facet" in stage:
            for branch in stage["$facet"].values():
                found.extend(lookups(branch))
    return found


def test_a_branch_of_a_frame_without_links_opens_no_link(database):
    frame = Frame(Order, links=False).facet(
        a=lambda branch: branch.sort("city.name")
    )
    assert lookups(stages(frame)) == []


def test_a_branch_of_a_frame_with_links_opens_the_link_when_read(database):
    frame = Frame(Order).facet(a=lambda branch: branch.sort("city.name"))
    assert len(lookups(stages(frame))) == 1


def test_a_branch_after_fetch_links_does_not_look_up_again(database):
    frame = Order.find(fetch_links=True).frame()
    own = len(lookups(stages(frame)))
    assert own == 1
    faceted = frame.facet(a=lambda branch: branch.sort("city.name"))
    assert len(lookups(stages(faceted))) == own


def test_a_branch_of_a_soft_delete_model_adds_no_implicit_filter(database):
    # green on the parent: it set the flag by hand
    pipeline = stages(Frame(Rank).facet(a=lambda branch: branch.sort("name")))
    assert pipeline[-1] == {"$facet": {"a": [{"$sort": {"name": 1}}]}}
    assert sum("$match" in stage for stage in pipeline) == 1


def test_a_link_opened_by_an_earlier_step_is_not_opened_again_in_a_branch(
    database,
):
    frame = (
        Frame(Order)
        .sort("city.name")
        .facet(a=lambda branch: branch.sort("city.name"))
    )
    assert len(lookups(stages(frame))) == 1


def test_a_branch_leaves_the_marked_link_targets_out_as_its_frame_does(
    database,
):
    frame = Frame(Folder).facet(a=lambda branch: branch.sort("stamp.code"))
    (found,) = lookups(stages(frame))
    assert found["$lookup"]["pipeline"] == [{"$match": {"_deleted_at": None}}]


def test_a_branch_keeps_the_marked_link_targets_when_its_find_asks_for_them(
    database,
):
    frame = (
        Folder.find(with_deleted=True)
        .frame()
        .facet(a=lambda branch: branch.sort("stamp.code"))
    )
    (found,) = lookups(stages(frame))
    assert "pipeline" not in found["$lookup"]
