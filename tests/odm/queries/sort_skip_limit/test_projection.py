"""`project()` and `projection_model=` of find(), find_one(), find_all() and
get() take a model class or None; anything else is a `QueryError` with a hint,
never a raw AttributeError from deep inside the query (docs/odm/find.md,
"Projections")."""

from dataclasses import dataclass

import pytest
from bson import ObjectId
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Entry(Document):
    label: str = ""
    number: int = 0


class Shape(BaseModel):
    label: str


@dataclass
class Plain:
    label: str


WRONG = [
    0,
    "",
    5,
    "label",
    {"label": 1},
    ["label"],
    Shape(label="x"),
    Plain,
]


@pytest.fixture
async def database():
    async with init(Entry) as database:
        yield database


def projected(query):
    """The fields the pipeline of a query asks for."""
    return set(query.to_pipeline()[-1]["$project"])


@pytest.mark.parametrize(
    "wrong", [5, "label", {"label": 1}, ["label"], Shape(label="x")]
)
def test_project_refuses_what_is_not_a_model_class(database, wrong):
    for query in (Entry.find(), Entry.find_one()):
        with pytest.raises(QueryError) as caught:
            query.project(wrong)
        message = str(caught.value)
        assert "project()" in message
        assert "model class" in message
        assert type(wrong).__name__ in message


def test_project_accepts_a_model_class_and_none(database):
    assert projected(Entry.find().project(Shape)) == {"label"}
    assert projected(Entry.find().project(None)) == projected(Entry.find())
    cleared = Entry.find().project(Shape).clear_projection()
    assert projected(cleared) == projected(Entry.find())


@pytest.mark.parametrize("wrong", WRONG)
@pytest.mark.parametrize(
    "name",
    [
        "find",
        "find_one",
        "find_all",
        "chained find",
        "chained find_many",
        "chained find_one",
    ],
)
def test_the_keyword_refuses_what_is_not_a_model_class(database, name, wrong):
    calls = {
        "find": lambda: Entry.find(projection_model=wrong),
        "find_one": lambda: Entry.find_one(projection_model=wrong),
        "find_all": lambda: Entry.find_all(projection_model=wrong),
        "chained find": lambda: Entry.find().find(projection_model=wrong),
        "chained find_many": lambda: Entry.find().find_many(
            projection_model=wrong
        ),
        "chained find_one": lambda: Entry.find_one().find_one(
            projection_model=wrong
        ),
    }

    with pytest.raises(QueryError) as caught:
        calls[name]()

    message = str(caught.value)
    assert "projection_model" in message
    assert "model class" in message
    assert getattr(wrong, "__name__", type(wrong).__name__) in message
    assert caught.value.beanie_hint


@pytest.mark.parametrize("wrong", WRONG)
async def test_get_refuses_what_is_not_a_model_class(database, wrong):
    with pytest.raises(QueryError) as caught:
        await Entry.get(ObjectId(), projection_model=wrong)

    assert "model class" in str(caught.value)
    assert caught.value.beanie_hint


async def test_the_keyword_accepts_a_model_class_and_none(database):
    assert projected(Entry.find(projection_model=Shape)) == {"label"}
    assert projected(Entry.find(projection_model=None)) == projected(
        Entry.find()
    )
    await Entry(label="x").insert()
    assert isinstance(await Entry.find_one(projection_model=Shape), Shape)


def test_project_and_the_keyword_say_the_same_thing(database):
    with pytest.raises(QueryError) as by_method:
        Entry.find().project(5)
    with pytest.raises(QueryError) as by_keyword:
        Entry.find(projection_model=5)

    # one helper: the same words and the same hint, only the caller differs
    assert by_method.value.beanie_hint == by_keyword.value.beanie_hint
