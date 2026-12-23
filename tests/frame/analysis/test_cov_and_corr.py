"""`agg.Cov`, `agg.CovPop` and `agg.Corr` (docs/frame/analysis.md "Analysis:
buckets, pivot, windows, statistics").

MongoDB has no covariance accumulator for `$group` (only an expression and a
window operator), so in `group_by().agg()` the three are built from sums of the
rows where BOTH inputs are numbers. In a window `Cov` and `CovPop` are the
native `$covarianceSamp` and `$covariancePop`; `Corr` has no window form. Every
result here is checked against the Python statistics module."""

import json
import statistics

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tick(Document):
    ticker: str
    day: int
    price: float | None = None
    volume: int | None = None


@pytest.fixture
async def database():
    async with init(Tick) as database:
        yield database


def prices():
    return Tick.find().frame()


def plain(built):
    return json.loads(json.dumps(built.get_aggregation_pipeline()))


def window_output(frame):
    return plain(frame)[0]["$setWindowFields"]["output"]["c"]


@pytest.mark.parametrize(
    "accumulator, operator",
    [(agg.Cov, "$covarianceSamp"), (agg.CovPop, "$covariancePop")],
)
def test_a_window_uses_the_native_operator(database, accumulator, operator):
    built = prices().with_columns(
        c=accumulator("price", "volume").over(partition_by="ticker")
    )
    assert window_output(built) == {operator: ["$price", "$volume"]}


def test_a_moving_window_keeps_its_bounds(database):
    built = prices().with_columns(
        c=agg.Cov("price", "volume").over(sort="day", window=3)
    )
    assert window_output(built)["window"] == {"documents": [-2, 0]}


def test_corr_has_no_window_form():
    with pytest.raises(QueryError, match="two steps"):
        agg.Corr("price", "volume").over(partition_by="ticker")


@pytest.mark.parametrize("make", [agg.Cov, agg.CovPop, agg.Corr])
def test_a_typo_in_either_name_raises_with_a_hint(database, make):
    with pytest.raises(QueryError, match="did you mean"):
        prices().group_by("ticker").agg(r=make("prce", "volume"))
    with pytest.raises(QueryError, match="did you mean"):
        prices().group_by("ticker").agg(r=make("price", "volum"))


@pytest.mark.parametrize("make", [agg.Cov, agg.CovPop, agg.Corr])
def test_model_fields_work_as_names(database, make):
    by_field = (
        prices().group_by(Tick.ticker).agg(r=make(Tick.price, Tick.volume))
    )
    by_text = prices().group_by("ticker").agg(r=make("price", "volume"))
    assert plain(by_field) == plain(by_text)


@pytest.mark.parametrize("make", [agg.Cov, agg.CovPop, agg.Corr])
def test_the_hidden_sums_do_not_reach_the_result(database, make):
    built = prices().group_by("ticker").agg(r=make("price", "volume"))
    project = plain(built)[-1]["$project"]
    assert list(project) == ["_id", "ticker", "r"]


def test_a_result_name_cannot_clash_with_the_sums(database):
    built = (
        prices()
        .group_by("ticker")
        .agg(r=agg.Corr("price", "volume"), s=agg.Corr("volume", "price"))
    )
    group = plain(built)[-2]["$group"]
    assert len(group) == len(set(group))


def test_an_expression_can_be_an_input(database):
    built = (
        prices()
        .group_by("ticker")
        .agg(r=agg.Corr(agg.Col("price") * 2, "volume"))
    )
    assert plain(built)


def test_the_columns_after_a_group_are_the_keys_and_the_results(database):
    built = (
        prices()
        .group_by("ticker")
        .agg(r=agg.Corr("price", "volume"))
        .select("ticker", "r")
    )
    assert plain(built)
    with pytest.raises(QueryError):
        prices().group_by("ticker").agg(r=agg.Corr("price", "volume")).select(
            "price"
        )


ROWS = {
    "A": [
        (1, 2.0, 10),
        (2, 4.5, 12),
        (3, 5.0, 15),
        (4, 9.5, 11),
        (5, 8.0, 20),
    ],
    "B": [(1, 1.0, 3), (2, 1.0, 5), (3, 1.0, 9)],  # price is constant
    "C": [(1, 2.0, 3)],  # one row
    "D": [(1, 1.0, 1), (2, 2.0, 2), (3, 3.0, 3)],  # perfect line
    "E": [(1, 3.0, 3), (2, 2.0, 6), (3, 1.0, 9)],  # perfect, falling
}


# rows that count as no pair: a null, a missing field, text
NOT_PAIRS = [
    ("A", 6, None, 50),
    ("A", 7, 99.0, None),
]


@pytest.fixture
async def data(database):
    await Tick.delete_all()
    for ticker, rows in ROWS.items():
        for day, price, volume in rows:
            await Tick(
                ticker=ticker, day=day, price=price, volume=volume
            ).insert()
    for ticker, day, price, volume in NOT_PAIRS:
        await Tick(ticker=ticker, day=day, price=price, volume=volume).insert()
    collection = Tick.get_pymongo_collection()
    await collection.insert_one({"ticker": "A", "day": 8, "price": 77.0})
    await collection.insert_one({"ticker": "A", "day": 9, "volume": 77})
    await collection.insert_one(
        {"ticker": "A", "day": 10, "price": "text", "volume": 5}
    )


def pairs(ticker):
    return [(p, v) for _, p, v in ROWS[ticker]]


def oracle(ticker):
    xs, ys = zip(*pairs(ticker), strict=True)
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    total = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    out = {
        "pop": total / n,
        "samp": total / (n - 1) if n > 1 else None,
        "corr": None,
    }
    if n > 1 and statistics.pstdev(xs) > 0 and statistics.pstdev(ys) > 0:
        out["corr"] = statistics.correlation(xs, ys)
    return out


async def grouped(**columns):
    rows = await prices().group_by("ticker").agg(**columns).to_list()
    return {row["ticker"]: row for row in rows}


@pytest.mark.parametrize("ticker", list(ROWS))
async def test_cov_per_group_matches_the_statistics_module(data, ticker):
    row = (await grouped(c=agg.Cov("price", "volume")))[ticker]
    expected = oracle(ticker)["samp"]
    if expected is None:
        assert row["c"] is None
    else:
        assert row["c"] == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("ticker", list(ROWS))
async def test_cov_pop_per_group_matches_the_statistics_module(data, ticker):
    row = (await grouped(c=agg.CovPop("price", "volume")))[ticker]
    assert row["c"] == pytest.approx(oracle(ticker)["pop"], abs=1e-9)


@pytest.mark.parametrize("ticker", list(ROWS))
async def test_corr_per_group_matches_the_statistics_module(data, ticker):
    row = (await grouped(c=agg.Corr("price", "volume")))[ticker]
    expected = oracle(ticker)["corr"]
    if expected is None:
        assert row["c"] is None
    else:
        assert row["c"] == pytest.approx(expected, abs=1e-9)


async def test_a_perfect_line_is_one_or_minus_one(data):
    rows = await grouped(c=agg.Corr("price", "volume"))
    assert rows["D"]["c"] == pytest.approx(1.0, abs=1e-12)
    assert rows["E"]["c"] == pytest.approx(-1.0, abs=1e-12)


async def test_a_constant_column_gives_null_not_an_error(data):
    rows = await grouped(
        c=agg.Corr("price", "volume"), v=agg.CovPop("price", "volume")
    )
    assert rows["B"]["c"] is None
    assert rows["B"]["v"] == pytest.approx(0.0, abs=1e-12)


async def test_one_row_gives_null_for_cov_and_corr_and_zero_for_pop(data):
    rows = await grouped(
        s=agg.Cov("price", "volume"),
        p=agg.CovPop("price", "volume"),
        c=agg.Corr("price", "volume"),
    )
    assert rows["C"]["s"] is None
    assert rows["C"]["p"] == pytest.approx(0.0, abs=1e-12)
    assert rows["C"]["c"] is None


async def test_rows_without_a_pair_are_skipped(data):
    # ticker A has a null, a missing field and a text next to its 5 pairs
    row = (await grouped(c=agg.Corr("price", "volume")))["A"]
    assert row["c"] == pytest.approx(oracle("A")["corr"], abs=1e-9)


async def test_the_other_accumulators_count_every_row_as_before(data):
    row = (
        await grouped(
            c=agg.Corr("price", "volume"), n=agg.Count(), a=agg.Avg("price")
        )
    )["A"]
    assert row["n"] == 10  # 5 pairs + 5 rows that are not
    assert row["a"] == pytest.approx(
        statistics.mean([p for p, _ in pairs("A")] + [99.0, 77.0]), abs=1e-9
    )


async def test_the_whole_collection_is_one_group(data):
    rows = (
        await prices().group_by().agg(c=agg.Corr("price", "volume")).to_list()
    )
    assert len(rows) == 1
    all_pairs = [(p, v) for t in ROWS for _, p, v in ROWS[t]]
    xs, ys = zip(*all_pairs, strict=True)
    assert rows[0]["c"] == pytest.approx(statistics.correlation(xs, ys))


async def test_three_in_one_group_do_not_mix_their_sums(data):
    rows = await grouped(
        s=agg.Cov("price", "volume"),
        p=agg.CovPop("price", "volume"),
        c=agg.Corr("price", "volume"),
        r=agg.Corr("volume", "price"),
    )
    a = oracle("A")
    assert rows["A"]["s"] == pytest.approx(a["samp"], abs=1e-9)
    assert rows["A"]["p"] == pytest.approx(a["pop"], abs=1e-9)
    assert rows["A"]["c"] == pytest.approx(a["corr"], abs=1e-9)
    assert rows["A"]["r"] == pytest.approx(a["corr"], abs=1e-9)


async def test_the_window_and_the_group_agree(data):
    grouped_rows = await grouped(
        s=agg.Cov("price", "volume"), p=agg.CovPop("price", "volume")
    )
    windowed = (
        await prices()
        .with_columns(
            s=agg.Cov("price", "volume").over(partition_by="ticker"),
            p=agg.CovPop("price", "volume").over(partition_by="ticker"),
        )
        .to_list()
    )
    for row in windowed:
        expected = grouped_rows[row["ticker"]]
        for column in "sp":
            if expected[column] is None:
                assert row[column] is None
            else:
                assert row[column] == pytest.approx(expected[column], abs=1e-9)


async def test_corr_is_computed_from_the_window_columns_in_two_steps(data):
    # the recipe the error message points to
    rows = (
        await prices()
        .filter(Tick.ticker == "A", Tick.day < 10)
        .drop_nulls("price", "volume")
        .with_columns(
            c=agg.Cov("price", "volume").over(partition_by="ticker"),
            a=agg.Std("price").over(partition_by="ticker"),
            b=agg.Std("volume").over(partition_by="ticker"),
        )
        .with_columns(r=agg.Col("c") / (agg.Col("a") * agg.Col("b")))
        .to_list()
    )
    row = next(r for r in rows if r["ticker"] == "A" and r["day"] == 1)
    assert row["r"] == pytest.approx(oracle("A")["corr"], abs=1e-9)


async def test_a_corr_after_a_filter_and_before_a_sort(data):
    rows = (
        await prices()
        .filter(Tick.day <= 5)
        .group_by("ticker")
        .agg(c=agg.Corr("price", "volume"))
        .sort("ticker")
        .to_list()
    )
    assert [r["ticker"] for r in rows] == ["A", "B", "C", "D", "E"]
    assert rows[0]["c"] == pytest.approx(oracle("A")["corr"], abs=1e-9)


async def test_corr_works_in_a_bucket(data):
    rows = (
        await prices()
        .bucket(Tick.day, boundaries=[1, 3, 6, 11])
        .agg(c=agg.Corr("price", "volume"), n=agg.Count())
        .to_list()
    )
    first = [(p, v) for t in ROWS for d, p, v in ROWS[t] if d < 3]
    xs, ys = zip(*first, strict=True)
    low = next(r for r in rows if r["bucket"] == 1)
    assert low["c"] == pytest.approx(statistics.correlation(xs, ys), abs=1e-9)


async def test_corr_works_in_a_facet_branch(data):
    result = (
        await prices()
        .facet(
            by_ticker=lambda f: f.group_by("ticker").agg(
                c=agg.Corr("price", "volume")
            )
        )
        .to_list()
    )
    assert result


def series(base, spread):
    xs = [base + i * spread for i in range(1, 51)]
    ys = [base + (i * 7 % 13 + i / 3) * spread for i in range(1, 51)]
    return xs, ys


async def corr_of(xs, ys):
    await Tick.delete_all()
    collection = Tick.get_pymongo_collection()
    await collection.insert_many(
        [
            {"ticker": "Z", "day": i, "price": x, "volume": y}
            for i, (x, y) in enumerate(zip(xs, ys, strict=True))
        ]
    )
    return (await grouped(c=agg.Corr("price", "volume")))["Z"]["c"]


@pytest.mark.parametrize(
    "base, spread, tolerance",
    [(1e3, 1, 1e-9), (1e5, 1, 1e-6), (1e2, 0.001, 1e-6)],
)
async def test_ordinary_values_are_accurate(data, base, spread, tolerance):
    xs, ys = series(base, spread)
    assert await corr_of(xs, ys) == pytest.approx(
        statistics.correlation(xs, ys), abs=tolerance
    )


@pytest.mark.parametrize(
    "base, spread", [(1e6, 1), (1e9, 1), (1e12, 1), (1e6, 0.01)]
)
async def test_values_too_big_for_their_spread_give_null(data, base, spread):
    xs, ys = series(base, spread)
    assert await corr_of(xs, ys) is None


async def test_cov_is_exact_where_corr_gives_up(data):
    # the window form is the server's own, with no sums
    xs, ys = series(1e9, 1)
    await corr_of(xs, ys)
    rows = (
        await prices()
        .with_columns(c=agg.CovPop("price", "volume").over())
        .to_list()
    )
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    expected = (
        sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / 50
    )
    assert rows[0]["c"] == pytest.approx(expected, rel=1e-6)
