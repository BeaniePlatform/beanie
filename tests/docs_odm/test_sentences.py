"""BEANI-659: sentences that the pages need, each checked against the code on
a real server: min() and max() give None when nothing matches, a target that is
repeated in a list of links gives two equal documents, an operator with no
operand is a QueryError."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.operators import And, Nor, Not, Or
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs" / "odm"
AGGREGATE = (DOCS / "aggregate.md").read_text(encoding="utf-8")
FIND = (DOCS / "find.md").read_text(encoding="utf-8")
RELATIONS = (DOCS / "relations.md").read_text(encoding="utf-8")


class SentTarget(Document):
    n: int = 0

    class Settings:
        name = "docs_659_sent_target"


class SentOwner(Document):
    targets: list[Link[SentTarget]] = []

    class Settings:
        name = "docs_659_sent_owner"


@pytest.fixture
async def rows():
    async with init(SentTarget, SentOwner, skip_search_indexes=True):
        yield


async def test_no_match_gives_none_for_all_four_aggregates(rows):
    query = SentTarget.find(SentTarget.n > 100)
    assert await query.sum(SentTarget.n) is None
    assert await query.avg(SentTarget.n) is None
    assert await query.min(SentTarget.n) is None
    assert await query.max(SentTarget.n) is None


def test_the_aggregate_page_names_all_four():
    assert (
        "If no document matches, `sum()`, `avg()`, `min()` and `max()` "
        "return `None`." in AGGREGATE
    )


async def test_a_repeated_target_gives_two_equal_documents(rows):
    target = await SentTarget(n=1).insert()
    owner = await SentOwner(targets=[target, target]).insert()
    loaded = await SentOwner.get(owner.id, fetch_links=True)
    first, second = loaded.targets
    assert first == second
    assert first is not second


def test_the_relations_page_says_two_equal_documents():
    assert "two equal documents" in RELATIONS


@pytest.mark.parametrize(
    "build",
    [lambda: Or(), lambda: And(), lambda: Nor(), lambda: Or(True)],
)
def test_an_operator_without_an_operand_is_a_query_error(rows, build):
    with pytest.raises(QueryError):
        SentTarget.find(build()).get_filter_query()


def test_not_takes_exactly_one_key(rows):
    for bad in ({}, {"a": 1, "b": 2}):
        with pytest.raises(QueryError):
            SentTarget.find(Not(bad)).get_filter_query()


def test_the_find_page_says_it():
    assert "`Or()`, `And()` and `Nor()` with no operand" in FIND
    assert "`Not` with no key or with two keys" in FIND
