"""The keywords of `Model.find` in code the reader reads (docs/batteries/
admin-data.md "Code instead of a pipeline"). The reader accepts the keywords
it honours (sort, skip, limit, with_children) and gives the pipeline they ask
for; any other keyword, which would do nothing, is a `CodeError` with a hint.
A call the Frame refuses and a model that was not set up are `CodeError`s
too, never a bare error."""

import pytest

from beanie import Document
from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code
from tests.support.database import init

pytestmark = pytest.mark.feature


class Found(Document):
    name: str
    total: float = 0


class NotSetUp(Document):
    total: float = 0


class Animal(Document):
    name: str = ""

    class Settings:
        is_root = True


class Dog(Animal):
    bark: bool = True


MODELS = {
    "Found": Found,
    "NotSetUp": NotSetUp,
    "Animal": Animal,
    "Dog": Dog,
}


@pytest.fixture
async def database():
    async with init(Found, Animal, Dog) as database:
        yield database


def read(source):
    return read_code(source, models=MODELS)


@pytest.mark.parametrize(
    "keyword",
    [
        "session=1",
        "projection_model=1",
        "nesting_depth=1000000000",
        "fetch_links=True",
        "ignore_cache=True",
    ],
)
@pytest.mark.usefixtures("database")
def test_a_keyword_of_find_that_does_nothing_is_refused(keyword):
    with pytest.raises(CodeError, match=keyword.split("=")[0]) as caught:
        read(f"Found.find({keyword})")
    assert "sort, skip, limit, with_children" in (
        caught.value.beanie_hint or ""
    )


@pytest.mark.usefixtures("database")
def test_a_refused_keyword_is_refused_on_a_chained_find_too():
    with pytest.raises(CodeError, match="session"):
        read("Found.find().find(session=1)")


@pytest.mark.usefixtures("database")
def test_find_with_a_value_that_is_not_a_filter_is_a_code_error():
    with pytest.raises(CodeError, match="criterion 1 is int"):
        read("Found.find(1)")


@pytest.mark.usefixtures("database")
def test_a_model_that_was_not_set_up_is_a_code_error():
    with pytest.raises(CodeError, match="NotSetUp"):
        read("NotSetUp.find(NotSetUp.total > 1)")


@pytest.mark.parametrize(
    "source, stages",
    [
        ("Animal.find(sort='name')", [{"$sort": {"name": 1}}]),
        ("Animal.find(skip=1)", [{"$skip": 1}]),
        ("Animal.find(limit=2)", [{"$limit": 2}]),
    ],
)
@pytest.mark.usefixtures("database")
def test_sort_skip_and_limit_give_their_stage(source, stages):
    pipeline = read(source).pipeline
    assert pipeline[-len(stages) :] == stages


@pytest.mark.usefixtures("database")
def test_a_filter_and_a_limit_are_both_kept():
    pipeline = read("Animal.find(Animal.name == 'rex', limit=3)").pipeline
    assert {"$limit": 3} in pipeline
    assert any("$match" in stage for stage in pipeline)


@pytest.mark.usefixtures("database")
def test_with_children_reads_the_child_classes_too():
    plain = read("Animal.find()").pipeline
    wide = read("Animal.find(with_children=True)").pipeline
    assert plain != wide
    assert "Animal.Dog" in str(wide)
