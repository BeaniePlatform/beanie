"""A field given as one text is one field in `unpivot`, `describe` and the other
steps that take a list of fields, not a list of its letters (docs/frame/errors.md
"Names")."""

import datetime
import json
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Listed(Document):
    name: str
    price: int = 0
    bucket: str = ""
    when: datetime.datetime | None = None


@pytest.fixture
async def database():
    async with init(Listed) as database:
        yield database


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def test_unpivot_takes_one_text_as_one_field(database):
    pipeline = stages(Frame(Listed).unpivot("price"))
    rows = pipeline[0]["$set"]["_unpivot"]
    assert rows == [{"variable": "price", "value": "$price"}]


def test_unpivot_takes_one_text_as_the_field_and_one_as_the_index(database):
    pipeline = stages(Frame(Listed).unpivot(on="price", index="name"))
    rows = pipeline[0]["$set"]["_unpivot"]
    assert rows == [{"variable": "price", "value": "$price"}]
    assert pipeline[-1]["$project"]["name"] == 1


def test_unpivot_takes_one_text_as_the_index(database):
    pipeline = stages(Frame(Listed).unpivot(on=["price"], index="name"))
    assert pipeline[-1]["$project"]["name"] == 1


def test_unpivot_after_a_raw_stage_does_not_split_the_text(database):
    frame = Frame(Listed).raw_stage({"$match": {}}).unpivot("name")
    rows = stages(frame)[-3]["$set"]["_unpivot"]
    assert [row["variable"] for row in rows] == ["name"]


def test_time_bucket_takes_one_text_as_one_key(database):
    text: Any = "ab"
    frame = (
        Frame(Listed)
        .raw_stage({"$match": {}})
        .time_bucket("when", "day", by=text)
        .agg()
    )
    group = next(s for s in stages(frame) if "$group" in s)["$group"]
    assert sorted(group["_id"]) == ["ab", "bucket"]


def test_time_bucket_by_a_key_named_like_the_interval_is_refused(database):
    with pytest.raises(QueryError, match="two keys would be named 'bucket'"):
        Frame(Listed).time_bucket("when", "day", by=("bucket",))


def test_time_bucket_by_a_tuple_still_works(database):
    frame = Frame(Listed).time_bucket("when", "day", by=("name",)).agg()
    group = next(s for s in stages(frame) if "$group" in s)["$group"]
    assert sorted(group["_id"]) == ["bucket", "name"]
