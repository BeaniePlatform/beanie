"""What `find`, `find_one` and `find_many` refuse: a criterion that is None
is a bug of the caller, a criterion that is neither a dictionary nor a
comparison is refused, both at the call and with a hint, and nothing is read
or written through such a query (docs/odm/find.md, "Criteria")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.contract


class Plain(Document):
    number: int = 0


@pytest.fixture
async def database():
    async with init(Plain) as database:
        await Plain.insert_many([Plain(number=n) for n in range(5)])
        yield database


@pytest.mark.parametrize(
    "build",
    [
        lambda: Plain.find(None),
        lambda: Plain.find_one(None),
        lambda: Plain.find_many(None),
        lambda: Plain.find(Plain.number > 0, None),
        lambda: Plain.find(Plain.number > 0).find(None),
        lambda: Plain.find_one(Plain.number > 0).find_one(None),
    ],
)
def test_a_none_criterion_is_refused_where_the_query_is_built(database, build):
    with pytest.raises(QueryError) as caught:
        build()

    assert "None" in str(caught.value)
    assert "bug of the caller" in caught.value.beanie_hint


async def test_nothing_is_written_through_a_none_criterion(database):
    with pytest.raises(QueryError):
        await Plain.find(None).delete()
    with pytest.raises(QueryError):
        await Plain.find_one(None).update({"$set": {"number": 9}})
    with pytest.raises(QueryError):
        await Plain.find_one(None).delete()

    assert await Plain.find().count() == 5
    assert await Plain.find(Plain.number == 9).count() == 0


async def test_the_criteria_that_are_fine_still_work(database):
    assert await Plain.find(Plain.number > 2).count() == 2
    assert await Plain.find({"number": 1}).count() == 1
    assert (await Plain.find_one(Plain.number == 4)).number == 4
    assert await Plain.find().count() == 5


@pytest.mark.parametrize(
    "build, text",
    [
        (lambda: Plain.find(5), "criterion 1 is int"),
        (lambda: Plain.find("x"), "criterion 1 is str"),
        (
            lambda: Plain.find_one(Plain.number == 1, 5),
            "criterion 2 is int",
        ),
        (lambda: Plain.find_many(5), "criterion 1 is int"),
    ],
    ids=[
        "int criterion",
        "text criterion",
        "second criterion of find_one",
        "criterion of find_many",
    ],
)
def test_a_criterion_that_is_not_a_dictionary_or_a_comparison_is_refused(
    database, build, text
):
    with pytest.raises(QueryError) as caught:
        build()

    assert text in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "build",
    [
        lambda: Plain.find(True),
        lambda: Plain.find(False),
        lambda: Plain.find_many(True),
        lambda: Plain.find_many(False),
        lambda: Plain.find_one(True),
        lambda: Plain.find_one(False),
        lambda: Plain.find(Plain.number > 0, False),
        lambda: Plain.find(Plain.number > 0).find(True),
        lambda: Plain.find_one(Plain.number > 0).find_one(False),
    ],
    ids=[
        "find(True)",
        "find(False)",
        "find_many(True)",
        "find_many(False)",
        "find_one(True)",
        "find_one(False)",
        "second criterion False",
        "chained find(True)",
        "chained find_one(False)",
    ],
)
def test_a_bool_criterion_is_refused_where_the_query_is_built(database, build):
    with pytest.raises(QueryError) as caught:
        build()

    assert "bool" in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "dict" in hint
    assert "expression" in hint
