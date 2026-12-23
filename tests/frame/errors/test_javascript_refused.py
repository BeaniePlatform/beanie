"""`filter` refuses a mapping that runs JavaScript, as `raw_stage` does
(docs/frame/reference.md "Raw stages")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Scripted(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Scripted) as database:
        yield database


def test_a_filter_with_where_is_refused(database):
    with pytest.raises(QueryError, match=r"\$where"):
        Frame(Scripted).filter({"$where": "sleep(1)"})


def test_a_filter_with_a_function_at_any_depth_is_refused(database):
    query = {
        "$expr": {
            "$function": {
                "body": "function(){return 1}",
                "args": [],
                "lang": "js",
            }
        }
    }
    with pytest.raises(QueryError, match=r"\$function"):
        Frame(Scripted).filter(query)


def test_a_filter_with_a_function_inside_and_is_refused(database):
    query = {"$and": [{"name": "a"}, {"$where": "1"}]}
    with pytest.raises(QueryError, match=r"\$where"):
        Frame(Scripted).filter(query)


def test_a_plain_filter_still_works(database):
    frame = Frame(Scripted).filter({"name": {"$regex": "^a"}})
    assert frame.get_aggregation_pipeline()[-1] == {
        "$match": {"name": {"$regex": "^a"}}
    }


def test_the_stages_are_not_a_public_attribute(database):
    frame = Frame(Scripted).limit(1)
    assert not hasattr(frame, "stages")
    assert frame.get_aggregation_pipeline() == [{"$limit": 1}]
