"""The arguments of the steps of a Frame are checked when the step is called
(docs/frame/reference.md): a wrong one is a `QueryError` with a hint, never a
stage that the server refuses later and never an error that is not a
`BeanieError`."""

import pytest

from beanie import Document, agg
from beanie.exceptions import BeanieError, QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Cell(Document):
    kind: int = 0
    region: int = 0
    amount: int = 0
    items: list[int] = []


@pytest.fixture
async def database():
    async with init(Cell) as database:
        yield database


@pytest.mark.parametrize("step", ["limit", "head", "tail", "sample"])
@pytest.mark.parametrize("bad", [0, -1, "a", 1.5, True, None])
def test_a_count_step_refuses_a_bad_number(database, step, bad):
    frame = Frame(Cell).sort("kind")
    named = "limit" if step == "head" else step  # head is another name
    with pytest.raises(
        QueryError, match=rf"{named} needs a positive whole number"
    ):
        getattr(frame, step)(bad)


@pytest.mark.parametrize("bad", [-1, "a", 1.5, True, None])
def test_skip_refuses_a_bad_number(database, bad):
    with pytest.raises(QueryError, match="skip needs a whole number"):
        Frame(Cell).skip(bad)


def test_skip_takes_zero(database):
    assert Frame(Cell).skip(0).get_aggregation_pipeline() == [{"$skip": 0}]


def test_a_good_number_still_builds_the_stage(database):
    assert Frame(Cell).limit(3).get_aggregation_pipeline() == [{"$limit": 3}]
    assert Frame(Cell).sample(2).get_aggregation_pipeline() == [
        {"$sample": {"size": 2}}
    ]


def test_the_text_of_the_refusal_names_the_value_and_the_least(database):
    with pytest.raises(QueryError) as caught:
        Frame(Cell).limit(-1)
    assert str(caught.value) == ("limit needs a positive whole number, got -1")


def test_top_checks_its_number(database):
    with pytest.raises(QueryError, match="top needs a positive whole number"):
        Frame(Cell).top("kind", n=0)


def test_a_refused_step_leaves_the_frame_as_it_was(database):
    frame = Frame(Cell).limit(2)
    with pytest.raises(QueryError):
        frame.skip(-1)
    assert frame.get_aggregation_pipeline() == [{"$limit": 2}]


@pytest.mark.parametrize("bad", [1, "a", [agg.Count()], None])
def test_agg_refuses_a_value_that_is_not_an_accumulator(database, bad):
    with pytest.raises(QueryError, match="n must be an accumulator") as seen:
        Frame(Cell).group_by("kind").agg(n=bad)
    assert "with_columns" in str(seen.value)


def test_agg_refuses_an_expression_that_is_not_an_accumulator(database):
    with pytest.raises(QueryError, match="n must be an accumulator"):
        Frame(Cell).group_by("kind").agg(n=agg.ArraySum("items"))


def test_a_bucket_agg_refuses_it_too(database):
    with pytest.raises(QueryError, match="n must be an accumulator"):
        Frame(Cell).bucket("kind", auto=2).agg(n=1)


def test_a_time_bucket_agg_refuses_it_too(database):
    with pytest.raises(QueryError, match="n must be an accumulator"):
        Frame(Cell).time_bucket("kind", "day").agg(n=1)


def test_pivot_refuses_a_value_that_is_not_an_accumulator(database):
    with pytest.raises(QueryError, match="value must be an accumulator"):
        Frame(Cell).pivot(
            index="kind",
            on="region",
            value=[agg.Sum("amount"), agg.Avg("amount")],
        )


def test_nothing_that_is_not_a_beanie_error_comes_out(database):
    for call in (
        lambda: Frame(Cell).group_by("kind").agg(n=1),
        lambda: Frame(Cell).pivot(
            index="kind", on="region", value=[agg.Sum("amount")]
        ),
    ):
        with pytest.raises(BeanieError):
            call()


def test_agg_still_takes_accumulators(database):
    got = (
        Frame(Cell)
        .group_by("kind")
        .agg(n=agg.Count())
        .get_aggregation_pipeline()
    )
    assert got[0] == {"$group": {"_id": {"kind": "$kind"}, "n": {"$sum": 1}}}


def test_bucket_refuses_boundaries_and_auto_together(database):
    with pytest.raises(QueryError, match="not both"):
        Frame(Cell).bucket("kind", boundaries=[0, 1], auto=2)


def test_bucket_still_takes_either_one(database):
    fixed = Frame(Cell).bucket("kind", boundaries=[0, 1]).agg()
    auto = Frame(Cell).bucket("kind", auto=2).agg()
    assert "$bucket" in fixed.get_aggregation_pipeline()[0]
    assert "$bucketAuto" in auto.get_aggregation_pipeline()[0]


@pytest.mark.parametrize("bad", [0, -1, "a", 1.5, True])
def test_bucket_auto_needs_a_whole_number(database, bad):
    with pytest.raises(QueryError, match="auto needs a positive whole number"):
        Frame(Cell).bucket("kind", auto=bad)


def test_time_bucket_refuses_an_unknown_unit(database):
    with pytest.raises(QueryError, match="unit must be one of") as caught:
        Frame(Cell).time_bucket("kind", "fortnight")
    assert "got 'fortnight'" in str(caught.value)


def test_time_bucket_says_the_same_as_date_trunc(database):
    with pytest.raises(QueryError) as step:
        Frame(Cell).time_bucket("kind", "fortnight")
    with pytest.raises(QueryError) as expression:
        agg.DateTrunc("kind", "fortnight")
    assert str(step.value) == str(expression.value)


@pytest.mark.parametrize("bad", [0, -1, "a", 1.5, True])
def test_time_bucket_every_needs_a_whole_number(database, bad):
    with pytest.raises(
        QueryError, match="every needs a positive whole number"
    ):
        Frame(Cell).time_bucket("kind", "hour", every=bad)


def test_time_bucket_still_builds_with_a_good_unit(database):
    got = (
        Frame(Cell)
        .time_bucket("kind", "day", every=2)
        .agg()
        .get_aggregation_pipeline()
    )
    assert got[0]["$group"]["_id"]["bucket"]["$dateTrunc"]["unit"] == "day"


def test_a_bucket_without_boundaries_or_auto_is_refused(database):
    with pytest.raises(QueryError, match="boundaries or auto"):
        Frame(Cell).bucket("kind")
