"""`Frame.columns` gives the names of the columns the result will have, in the
order of the result, or None when they cannot be known before the query runs
(docs/frame/index.md "Columns"). Every case is checked against the keys of a
real result row."""

import datetime

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.feature


class Tick(Document):
    ticker: str
    day: int
    price: float | None = None
    volume: int | None = None


class Everything(Document):
    model_config = ConfigDict(populate_by_name=True)

    text: str = ""
    other_text: str = ""
    num: float = 0.0
    other_num: float = 0.0
    when: datetime.datetime | None = None
    other_when: datetime.datetime | None = None
    numbers: list[int] = []
    renamed: str = Field("", alias="legacy_name")


class OpenRecord(Document):
    """A model that takes any field, so its names are not known."""

    model_config = ConfigDict(extra="allow")

    text: str = ""


class BuyerPart(BaseModel):
    country: str
    tier: str


class Order(Document):
    customer: BuyerPart
    items: list[str]
    placed: datetime.datetime | None = None


class Account(Document):
    name: str
    note: str = ""


@pytest.fixture
async def database():
    async with init(Tick, Everything, OpenRecord, Order, Account) as database:
        yield database


def prices():
    return Tick.find().frame()


@pytest.fixture
async def data(database):
    for ticker, day, price, volume in [
        ("A", 1, 10.0, 100),
        ("A", 2, 12.0, 130),
        ("B", 1, 5.0, 300),
        ("B", 2, 6.0, 250),
    ]:
        await Tick(ticker=ticker, day=day, price=price, volume=volume).insert()


CASES = {
    "start": lambda f: f,
    "filter": lambda f: f.filter(Tick.day > 0),
    "sort": lambda f: f.sort("day"),
    "limit": lambda f: f.sort("day").limit(2),
    "with_columns new": lambda f: f.with_columns(total=agg.Col("price") * 2),
    "with_columns two": lambda f: f.with_columns(
        a=agg.Col("price") * 2, b=agg.Col("volume") + 1
    ),
    "with_columns existing": lambda f: f.with_columns(
        price=agg.Col("price") * 2
    ),
    "with_columns window": lambda f: f.with_columns(
        s=agg.Sum("price").over(partition_by="ticker")
    ),
    "select": lambda f: f.select("ticker", "price"),
    "select reversed": lambda f: f.select("price", "ticker"),
    "select named": lambda f: f.select("ticker", total=agg.Col("price") * 2),
    "select named existing": lambda f: f.select(
        "ticker", price=agg.Col("price") * 2
    ),
    "select nested": lambda f: f.with_columns(
        o=agg.Lit({"a": 1, "b": 2})
    ).select("o.a", "ticker"),
    "join": lambda f: f.join(Tick, left_on="ticker", right_on="ticker"),
    "join named": lambda f: f.join(
        Tick, left_on="ticker", right_on="ticker", as_="other"
    ),
    "lookup": lambda f: f.lookup(
        Tick, left_on="ticker", right_on="ticker", as_="rows"
    ),
    "drop id": lambda f: f.drop("_id"),
    "skip": lambda f: f.sort("day").skip(1),
    "facet": lambda f: f.facet(
        a=lambda g: g.group_by("ticker").agg(n=agg.Count()),
        b=lambda g: g.count(),
    ),
    "drop": lambda f: f.drop("volume"),
    "rename": lambda f: f.rename(price="cost"),
    "group_by": lambda f: f.group_by("ticker").agg(
        n=agg.Count(), total=agg.Sum("price")
    ),
    "group_by two keys": lambda f: f.group_by("ticker", "day").agg(
        total=agg.Sum("price")
    ),
    "group_by none": lambda f: f.group_by().agg(n=agg.Count()),
    "group_by corr": lambda f: f.group_by("ticker").agg(
        r=agg.Cov("price", "volume")
    ),
    "group then with_columns": lambda f: (
        f.group_by("ticker")
        .agg(total=agg.Sum("price"))
        .with_columns(half=agg.Col("total") / 2)
    ),
    "count": lambda f: f.count(),
    "count named": lambda f: f.count("rows"),
    "drop_nulls": lambda f: f.drop_nulls("price"),
    "fill_null": lambda f: f.fill_null(price=0),
    "unique": lambda f: f.unique("ticker"),
    "explode": lambda f: f.with_columns(xs=agg.Lit([1, 2])).explode("xs"),
    "explode index": lambda f: f.with_columns(xs=agg.Lit([1, 2])).explode(
        "xs", index="i"
    ),
    "forward_fill": lambda f: f.forward_fill("price", sort="day"),
    "describe": lambda f: f.describe("price"),
    "describe median": lambda f: f.describe("price", median=True),
    "top": lambda f: f.top("price", n=1),
    "bucket": lambda f: f.bucket(Tick.day, boundaries=[0, 2, 5]).agg(
        n=agg.Count()
    ),
    "bucket auto": lambda f: f.bucket(Tick.day, auto=2).agg(n=agg.Count()),
    "unpivot": lambda f: f.unpivot(index=["ticker"], on=["price", "volume"]),
}


NEEDS_SEVEN = {"describe median"}


@pytest.mark.parametrize("case", list(CASES))
async def test_the_columns_match_the_first_row_of_the_result_of_every_step(
    database, data, case
):
    if case in NEEDS_SEVEN:
        await require_server_version(database.client, (7, 0))
    frame = CASES[case](prices())
    rows = await frame.to_list()
    assert rows, case
    expected = [name for name in rows[0] if name != "_id"] or None
    got = frame.columns
    assert got is not None
    # _id is in the columns when the result has it
    assert [name for name in got if name != "_id"] == expected, case
    assert ("_id" in got) == ("_id" in rows[0]), case


def test_a_fresh_frame_lists_the_model_fields(database):
    assert prices().columns == ["_id", "ticker", "day", "price", "volume"]


def test_columns_is_a_copy(database):
    frame = prices()
    frame.columns.append("x")
    assert "x" not in frame.columns


@pytest.mark.parametrize(
    "build",
    [
        lambda f: f.raw_stage({"$match": {}}),
        lambda f: f.pivot(index="ticker", on="day"),
        lambda f: f.concat(Tick),
    ],
    ids=["raw_stage", "pivot", "concat"],
)
def test_after_a_step_that_depends_on_data_they_are_not_known(database, build):
    assert build(prices()).columns is None


def test_a_model_that_takes_extra_fields_is_not_known(database):
    assert OpenRecord.find().frame().columns is None


def test_asking_changes_nothing(database):
    frame = prices().group_by("ticker").agg(n=agg.Count())
    before = frame.get_aggregation_pipeline()
    frame.columns
    assert frame.get_aggregation_pipeline() == before


def test_nested_models_are_one_column(database):
    columns = Order.find().frame().columns
    assert columns == ["_id", "customer", "items", "placed"]


@pytest.fixture
async def everything(database):
    await Everything(
        text="a",
        other_text="b",
        num=1.0,
        other_num=2.0,
        when=datetime.datetime(2024, 1, 2),
        other_when=datetime.datetime(2024, 1, 3),
        numbers=[1, 2],
        renamed="old",
    ).insert()


async def test_a_field_with_an_alias_is_listed_under_its_alias(everything):
    frame = Everything.find().frame()
    row = (await frame.to_list())[0]
    assert [c for c in frame.columns if c != "_id"] == [
        k for k in row if k != "_id"
    ]
    assert "legacy_name" in frame.columns
    assert "renamed" not in frame.columns


async def test_a_time_bucket_has_its_bucket_and_results_as_columns(everything):
    frame = (
        Everything.find().frame().time_bucket("when", "day").agg(n=agg.Count())
    )
    row = (await frame.to_list())[0]
    assert frame.columns == list(row)


async def test_a_group_by_two_fields_has_both_keys_and_the_results_as_columns(
    everything,
):
    frame = (
        Everything.find().frame().group_by("text", "num").agg(n=agg.Count())
    )
    assert frame.columns == list((await frame.to_list())[0])


def test_select_after_a_group_does_not_list_an_id_the_rows_do_not_have(
    database,
):
    frame = Frame(Account).group_by("name").agg(n=agg.Count()).select("name")
    assert frame.columns == ["name"]


def test_select_of_a_plain_frame_still_lists_the_id(database):
    assert Frame(Account).select("name").columns == ["_id", "name"]
