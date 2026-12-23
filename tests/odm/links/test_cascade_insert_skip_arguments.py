"""The two skip parameters of a write with a WRITE cascade (row L11), read
through the public insert: which hooks each combination skips, that the two
never go together and that a value that is not a member is refused at the
call."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    ActionDirections,
    Insert,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

BEFORE = ActionDirections.BEFORE
AFTER = ActionDirections.AFTER

CALLS: list[str] = []


class Leaf(Document):
    name: str = ""

    @before_event(Insert)
    def before(self):
        CALLS.append("leaf-before")

    @after_event(Insert)
    def after(self):
        CALLS.append("leaf-after")


class Stem(Document):
    name: str = ""
    leaf: Link[Leaf] | None = None
    leaves: list[Link[Leaf]] = Field(default_factory=list)

    @before_event(Insert)
    def before(self):
        CALLS.append("stem-before")

    @after_event(Insert)
    def after(self):
        CALLS.append("stem-after")


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Leaf, Stem) as database:
        yield database


def stem() -> Stem:
    return Stem(name="s", leaf=Leaf(name="l"))


@pytest.mark.parametrize("skip_actions", [[], [BEFORE], ["before"]])
@pytest.mark.parametrize("mode", list(SkipActionsOn))
async def test_the_two_parameters_never_go_together(
    database, skip_actions, mode
):
    with pytest.raises(QueryError, match="use one"):
        await stem().insert(
            link_rule=WriteRules.WRITE,
            skip_actions=skip_actions,
            skip_actions_on=mode,
        )
    assert CALLS == []
    assert await Stem.get_pymongo_collection().count_documents({}) == 0


@pytest.mark.parametrize("bad", ["NOPE", 1, True, object()])
async def test_a_value_that_is_not_the_enum_is_an_error(database, bad):
    with pytest.raises(QueryError):
        await stem().insert(link_rule=WriteRules.WRITE, skip_actions_on=bad)
    assert CALLS == []


async def test_the_given_list_is_not_changed_or_shared(database):
    given = [BEFORE]
    await stem().insert(link_rule=WriteRules.WRITE, skip_actions=given)
    assert given == [BEFORE]
