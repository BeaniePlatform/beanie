"""A value of a filter that holds itself (`c = [1]; c.append(c)`) is refused
with a `QueryError` and a hint, not with Python's `RecursionError`
(docs/odm/find.md, "Criteria")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.contract


class Sale(Document):
    title: str = ""


@pytest.fixture
async def database():
    async with init(Sale) as database:
        yield database


MESSAGE = "a value that holds itself cannot be sent to the database"
HINT = (
    "Build the value without a loop: a list or a dict may not contain itself."
)


def holding_itself():
    cyclic: list = [1]
    cyclic.append(cyclic)
    return cyclic


@pytest.mark.parametrize(
    "build",
    [
        lambda c: Frame(Sale).filter({"title": {"$in": c}}),
        lambda c: Frame(Sale).filter({"$and": c}),
        lambda c: Frame(Sale).raw_stage({"$match": {"title": c}}),
        lambda c: Frame(Sale).with_columns(label=c),
    ],
)
def test_a_list_that_holds_itself_is_refused_with_a_hint(database, build):
    with pytest.raises(QueryError) as caught:
        build(holding_itself())
    assert str(caught.value) == MESSAGE
    assert caught.value.beanie_hint == HINT
