"""The expression library of `beanie.agg` (docs/frame/columns.md "Functions"):
text, date, math, null and type functions that work wherever an expression is
accepted: the expression each one builds, what each one refuses with a hint,
and the values it gives on real rows.

Shapes are compared as plain data: a field object compares equal to anything,
so an expression is turned into json first."""

import datetime
import json

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class BuyerPart(BaseModel):
    country: str
    tier: str


class OrderLinePart(BaseModel):
    sku: str
    qty: int


class Order(Document):
    customer: BuyerPart
    items: list[OrderLinePart]
    placed: datetime.datetime | None = None


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: PydanticObjectId | None = None


@pytest.fixture
async def database():
    async with init(Order, Product) as database:
        yield database


def plain(value):
    return json.loads(json.dumps(value, default=str))


def expr(function):
    return plain(function.expr)


# ------------------------------------------------------------------ text


def test_upper_lower_and_length_read_a_text(database):
    assert expr(agg.Upper(Product.name)) == {"$toUpper": "$name"}
    assert expr(agg.Lower("name")) == {"$toLower": "$name"}
    assert expr(agg.Length(Product.name)) == {"$strLenCP": "$name"}


def test_concat_reads_fields_and_text(database):
    result = agg.Concat(Product.category, "-", Product.name)
    assert expr(result) == {"$concat": ["$category", "-", "$name"]}


def test_a_text_that_starts_with_a_dollar_is_text(database):
    assert expr(agg.Concat("$x", Product.name)) == {
        "$concat": [{"$literal": "$x"}, "$name"]
    }


def test_a_slice_has_a_length_or_runs_to_the_end(database):
    assert expr(agg.Slice(Product.name, 1, 3)) == {
        "$substrCP": ["$name", 1, 3]
    }
    assert expr(agg.Slice(Product.name, 2)) == {
        "$substrCP": ["$name", 2, {"$strLenCP": "$name"}]
    }


def test_strip_trims_spaces_or_the_given_characters(database):
    assert expr(agg.Strip(Product.name)) == {"$trim": {"input": "$name"}}
    assert expr(agg.Strip(Product.name, "x")) == {
        "$trim": {"input": "$name", "chars": "x"}
    }


def test_replace_changes_every_match_or_only_the_first(database):
    assert expr(agg.ReplaceAll(Product.name, "a", "b")) == {
        "$replaceAll": {"input": "$name", "find": "a", "replacement": "b"}
    }
    assert expr(agg.ReplaceAll(Product.name, "a", "b", first=True)) == {
        "$replaceOne": {"input": "$name", "find": "a", "replacement": "b"}
    }


def test_split_makes_a_list_of_parts(database):
    assert expr(agg.Split(Product.name, " ")) == {"$split": ["$name", " "]}


def test_contains_is_literal_by_default(database):
    assert expr(agg.Contains(Product.name, "a.b")) == {
        "$regexMatch": {"input": "$name", "regex": "a\\.b"}
    }


def test_contains_as_a_regex_and_without_case(database):
    result = agg.Contains(Product.name, "^a", literal=False, ignore_case=True)
    assert expr(result) == {
        "$regexMatch": {"input": "$name", "regex": "^a", "options": "i"}
    }


def test_starts_with_and_ends_with_compare_the_edges(database):
    assert expr(agg.StartsWith(Product.name, "a+")) == {
        "$regexMatch": {"input": "$name", "regex": "^a\\+"}
    }
    assert expr(agg.EndsWith(Product.name, "z")) == {
        "$regexMatch": {"input": "$name", "regex": "z$"}
    }


# ----------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "function, operator",
    [
        (agg.Year, "$year"),
        (agg.Month, "$month"),
        (agg.Day, "$dayOfMonth"),
        (agg.Hour, "$hour"),
        (agg.Minute, "$minute"),
        (agg.Second, "$second"),
        (agg.Weekday, "$isoDayOfWeek"),
    ],
)
def test_date_parts_are_read_from_a_date(database, function, operator):
    assert expr(function(Order.placed)) == {operator: "$placed"}
    assert expr(function(Order.placed, timezone="Europe/Berlin")) == {
        operator: {"date": "$placed", "timezone": "Europe/Berlin"}
    }


def test_date_diff_counts_the_units_between_two_dates(database):
    result = agg.DateDiff(Order.placed, "other", "day")
    assert expr(result) == {
        "$dateDiff": {
            "startDate": "$placed",
            "endDate": "$other",
            "unit": "day",
        }
    }


def test_date_diff_takes_a_date_value_too(database):
    end = datetime.datetime(2025, 1, 2, tzinfo=datetime.UTC)
    result = agg.DateDiff(Order.placed, end, "hour", timezone="UTC")
    assert plain(result.expr["$dateDiff"]["endDate"]) == plain(end)
    assert result.expr["$dateDiff"]["timezone"] == "UTC"


def test_date_add_moves_a_date_by_a_unit(database):
    assert expr(agg.DateAdd(Order.placed, 7, "day")) == {
        "$dateAdd": {"startDate": "$placed", "unit": "day", "amount": 7}
    }


def test_date_trunc_cuts_a_date_to_a_unit(database):
    assert expr(agg.DateTrunc(Order.placed, "month")) == {
        "$dateTrunc": {"date": "$placed", "unit": "month"}
    }
    assert expr(
        agg.DateTrunc(Order.placed, "day", every=2, timezone="UTC")
    ) == {
        "$dateTrunc": {
            "date": "$placed",
            "unit": "day",
            "binSize": 2,
            "timezone": "UTC",
        }
    }


def test_a_date_is_formatted_and_parsed(database):
    assert expr(agg.FormatDate(Order.placed)) == {
        "$dateToString": {"date": "$placed", "format": "%Y-%m-%d"}
    }
    assert expr(agg.ParseDate("text", "%d.%m.%Y", on_error=None)) == {
        "$dateFromString": {
            "dateString": "$text",
            "format": "%d.%m.%Y",
            "onError": None,
        }
    }


# ------------------------------------------------------------------ math


def test_round_and_the_unary_math_functions_build_their_operators(database):
    assert expr(agg.Round(Product.price)) == {"$round": ["$price", 0]}
    assert expr(agg.Round(Product.price, 2)) == {"$round": ["$price", 2]}
    assert expr(agg.Abs(Product.price)) == {"$abs": "$price"}
    assert expr(agg.Ceil(Product.price)) == {"$ceil": "$price"}
    assert expr(agg.Floor(Product.price)) == {"$floor": "$price"}
    assert expr(agg.Sqrt(Product.price)) == {"$sqrt": "$price"}


def test_pow_and_mod_build_their_operators(database):
    assert expr(agg.Pow(Product.price, 2)) == {"$pow": ["$price", 2]}
    assert expr(agg.Mod(Product.price, 3)) == {"$mod": ["$price", 3]}


def test_least_greatest_and_clip_build_their_operators(database):
    assert expr(agg.Least(Product.price, 10)) == {"$min": ["$price", 10]}
    assert expr(agg.Greatest(Product.price, 0, "other")) == {
        "$max": ["$price", 0, "$other"]
    }
    assert expr(agg.Greatest(Product.price, agg.Lit("other"))) == {
        "$max": ["$price", {"$literal": "other"}]
    }
    assert expr(agg.Clip(Product.price, 0, 10)) == {
        "$min": [{"$max": ["$price", 0]}, 10]
    }
    assert expr(agg.Clip(Product.price, low=0)) == {"$max": ["$price", 0]}


# ------------------------------------------------------------ null, type


def test_coalesce_takes_the_first_value_that_is_not_null(database):
    assert expr(agg.Coalesce(Product.supplier_id, "none")) == {
        "$ifNull": ["$supplier_id", "none"]
    }
    assert expr(agg.Coalesce("a", "b", 0)) == {
        "$ifNull": ["$a", {"$ifNull": ["b", 0]}]
    }


def test_is_null_includes_a_missing_field(database):
    assert expr(agg.IsNull(Product.supplier_id)) == {
        "$lte": ["$supplier_id", None]
    }
    assert expr(agg.NotNull(Product.supplier_id)) == {
        "$gt": ["$supplier_id", None]
    }


def test_cast_builds_the_conversion(database):
    assert expr(agg.Cast(Product.price, "int")) == {
        "$convert": {"input": "$price", "to": "int"}
    }
    assert expr(
        agg.Cast(Product.name, "double", on_error=0, on_null=None)
    ) == {
        "$convert": {
            "input": "$name",
            "to": "double",
            "onError": 0,
            "onNull": None,
        }
    }


def test_at_lit_col_and_op_build_their_expressions(database):
    assert expr(agg.At(Order.items, 0)) == {"$arrayElemAt": ["$items", 0]}
    assert expr(agg.Lit("$x")) == {"$literal": "$x"}
    assert expr(agg.Col("revenue")) == "$revenue"
    assert expr(agg.Op("$toLong", Product.price)) == {"$toLong": "$price"}
    assert expr(agg.Op("$pow", Product.price, 2)) == {"$pow": ["$price", 2]}


# ------------------------------------------------------- where they work


def test_a_function_nests_and_does_arithmetic(database):
    result = agg.Round(Product.price * 1.2, 1) + agg.Length(Product.name)
    assert expr(result) == {
        "$add": [
            {"$round": [{"$multiply": ["$price", 1.2]}, 1]},
            {"$strLenCP": "$name"},
        ]
    }


def test_a_function_in_with_columns_filter_and_when(database):
    frame = (
        Product.find()
        .frame()
        .with_columns(shout=agg.Upper(Product.name))
        .filter(agg.Length(Product.name) > 3)
        .with_columns(
            size=agg.When(agg.Length(Product.name) > 3, "long", "short")
        )
    )
    assert plain(frame.get_aggregation_pipeline()) == [
        {"$set": {"shout": {"$toUpper": "$name"}}},
        {"$match": {"$expr": {"$gt": [{"$strLenCP": "$name"}, 3]}}},
        {
            "$set": {
                "size": {
                    "$cond": [
                        {"$gt": [{"$strLenCP": "$name"}, 3]},
                        "long",
                        "short",
                    ]
                }
            }
        },
    ]


def test_a_function_inside_accumulators(database):
    frame = (
        Product.find()
        .frame()
        .group_by(Product.category)
        .agg(
            total=agg.Sum(agg.Round(Product.price)),
            names=agg.CountDistinct(agg.Lower(Product.name)),
            median=agg.Median(agg.Round(Product.price), approximate=True),
            p9=agg.Quantile(agg.Abs(Product.price), 0.9),
        )
    )
    group = plain(frame.get_aggregation_pipeline())[0]["$group"]
    assert group["total"] == {"$sum": {"$round": ["$price", 0]}}
    assert group["names"] == {"$addToSet": {"$toLower": "$name"}}
    assert group["median"] == {
        "$median": {
            "input": {"$round": ["$price", 0]},
            "method": "approximate",
        }
    }
    assert group["p9"]["$percentile"]["input"] == {"$abs": "$price"}


def test_a_function_as_a_group_key(database):
    frame = (
        Order.find()
        .frame()
        .group_by(year=agg.Year(Order.placed))
        .agg(n=agg.Count())
    )
    stages = plain(frame.get_aggregation_pipeline())
    assert stages[0]["$group"]["_id"] == {"year": {"$year": "$placed"}}
    assert stages[1]["$project"]["year"] == "$_id.year"


def test_a_group_key_that_is_an_expression_needs_a_name(database):
    with pytest.raises(QueryError, match="name"):
        Order.find().frame().group_by(agg.Year(Order.placed))


# ----------------------------------------------------------------- errors


def test_a_wrong_unit_is_refused_with_the_allowed_ones(database):
    with pytest.raises(QueryError, match="day") as caught:
        agg.DateDiff(Order.placed, "other", "days")
    assert "month" in str(caught.value)
    with pytest.raises(QueryError, match="unit"):
        agg.DateAdd(Order.placed, 1, "fortnight")
    with pytest.raises(QueryError, match="unit"):
        agg.DateTrunc(Order.placed, "decade")


def test_a_wrong_type_is_refused(database):
    with pytest.raises(QueryError, match="int") as caught:
        agg.Cast(Product.price, "integer")
    assert "double" in str(caught.value)


def test_too_few_values_are_refused(database):
    with pytest.raises(QueryError, match="at least two"):
        agg.Least(Product.price)
    with pytest.raises(QueryError, match="at least two"):
        agg.Coalesce(Product.price)
    with pytest.raises(QueryError, match="low or high"):
        agg.Clip(Product.price)


def test_op_checks_the_operator(database):
    with pytest.raises(QueryError, match=r"\$"):
        agg.Op("toUpper", Product.name)
    with pytest.raises(QueryError, match="JavaScript"):
        agg.Op("$function", Product.name)
    with pytest.raises(QueryError, match="JavaScript"):
        agg.Op("$accumulator")


def test_an_empty_field_name_is_refused(database):
    with pytest.raises(QueryError, match="field"):
        agg.Upper("")


# ----------------------------------------------------------- on real data


@pytest.fixture
async def products(database):
    await Product(name="  Ham ", category="meat", price=1.234).insert()
    await Product(name="tony's", category="choc", price=2.5).insert()
    await Product(name="Choc", category="choc", price=-3.0).insert()


async def column(frame, name):
    rows = await frame.to_list()
    return [row[name] for row in rows]


async def test_text_functions_give_the_texts_on_data(products):
    rows = await (
        Product.find()
        .frame()
        .with_columns(
            shout=agg.Upper(Product.name),
            clean=agg.Strip(Product.name),
            size=agg.Length(Product.name),
            tag=agg.Concat(Product.category, "-", Product.name),
            first=agg.Slice(Product.name, 0, 2),
        )
        .sort("name")
        .to_list()
    )
    assert [r["shout"] for r in rows] == ["  HAM ", "CHOC", "TONY'S"]
    assert [r["clean"] for r in rows] == ["Ham", "Choc", "tony's"]
    assert [r["size"] for r in rows] == [6, 4, 6]
    assert [r["tag"] for r in rows][1] == "choc-Choc"
    assert [r["first"] for r in rows] == ["  ", "Ch", "to"]


async def test_contains_and_replace_find_and_change_rows_on_data(products):
    rows = await (
        Product.find()
        .frame()
        .filter(agg.Contains(Product.name, "CH", ignore_case=True))
        .count("n")
        .to_list()
    )
    assert rows == [{"n": 1}]
    names = await column(
        Product.find()
        .frame()
        .filter(agg.StartsWith(Product.name, "to"))
        .with_columns(x=agg.ReplaceAll(Product.name, "'", "")),
        "x",
    )
    assert names == ["tonys"]


async def test_replace_all_and_replace_first_differ_on_data(products):
    rows = await (
        Product.find()
        .frame()
        .filter(agg.StartsWith(Product.name, "  "))
        .with_columns(
            every=agg.ReplaceAll(Product.name, " ", "_"),
            first=agg.ReplaceAll(Product.name, " ", "_", first=True),
        )
        .to_list()
    )
    assert [(r["every"], r["first"]) for r in rows] == [("__Ham_", "_ Ham ")]


async def test_math_functions_give_the_numbers_on_data(products):
    rows = await (
        Product.find()
        .frame()
        .with_columns(
            r=agg.Round(Product.price, 1),
            a=agg.Abs(Product.price),
            c=agg.Clip(Product.price, 0, 2),
            low=agg.Least(Product.price, 2),
        )
        .sort("price")
        .to_list()
    )
    assert [r["r"] for r in rows] == [-3.0, 1.2, 2.5]
    assert [r["a"] for r in rows] == [3.0, 1.234, 2.5]
    assert [r["c"] for r in rows] == [0, 1.234, 2]
    assert [r["low"] for r in rows] == [-3.0, 1.234, 2]


async def test_null_and_cast_functions_give_their_values_on_data(products):
    rows = await (
        Product.find()
        .frame()
        .with_columns(
            who=agg.Coalesce(Product.supplier_id, "nobody"),
            missing=agg.IsNull(Product.supplier_id),
            whole=agg.Cast(Product.price, "int"),
            number=agg.Cast(Product.name, "double", on_error=-1),
        )
        .sort("price")
        .to_list()
    )
    assert {r["who"] for r in rows} == {"nobody"}
    assert all(r["missing"] is True for r in rows)
    assert [r["whole"] for r in rows] == [-3, 1, 2]
    assert [r["number"] for r in rows] == [-1, -1, -1]


@pytest.fixture
async def orders(database):
    utc = datetime.UTC
    for placed in (
        datetime.datetime(2025, 1, 6, 23, 30, tzinfo=utc),  # a Monday
        datetime.datetime(2025, 1, 12, 1, 0, tzinfo=utc),  # a Sunday
        datetime.datetime(2026, 3, 1, 12, 0, tzinfo=utc),
        None,
    ):
        await Order(
            customer={"country": "DE", "tier": "gold"},
            items=[],
            placed=placed,
        ).insert()


async def test_date_functions_give_the_parts_on_data(orders):
    rows = await (
        Order.find()
        .frame()
        .filter(agg.NotNull(Order.placed))
        .with_columns(
            year=agg.Year(Order.placed),
            weekday=agg.Weekday(Order.placed),
            berlin=agg.Day(Order.placed, timezone="Europe/Berlin"),
            text=agg.FormatDate(Order.placed),
            week_later=agg.DateAdd(Order.placed, 7, "day"),
            month=agg.DateTrunc(Order.placed, "month"),
        )
        .sort("placed")
        .to_list()
    )
    assert [r["year"] for r in rows] == [2025, 2025, 2026]
    assert [r["weekday"] for r in rows] == [1, 7, 7]
    # 23:30 UTC on the 6th is already the 7th in Berlin.
    assert rows[0]["berlin"] == 7
    assert [r["text"] for r in rows] == [
        "2025-01-06",
        "2025-01-12",
        "2026-03-01",
    ]
    assert rows[0]["week_later"].day == 13
    assert rows[2]["month"].day == 1


async def test_date_diff_and_a_group_by_year_give_the_counts(orders):
    rows = await (
        Order.find()
        .frame()
        .filter(agg.NotNull(Order.placed))
        .group_by(year=agg.Year(Order.placed))
        .agg(n=agg.Count())
        .sort("year")
        .to_list()
    )
    assert rows == [{"year": 2025, "n": 2}, {"year": 2026, "n": 1}]
    gap = await (
        Order.find()
        .frame()
        .filter(agg.NotNull(Order.placed))
        .with_columns(
            days=agg.DateDiff(
                Order.placed,
                datetime.datetime(2026, 3, 1, tzinfo=datetime.UTC),
                "day",
            )
        )
        .sort("placed")
        .to_list()
    )
    assert [r["days"] for r in gap] == [419, 413, 0]


async def test_a_text_is_parsed_into_a_date(orders):
    rows = await (
        Order.find()
        .frame()
        .limit(1)
        .with_columns(parsed=agg.ParseDate(agg.Lit("24.12.2025"), "%d.%m.%Y"))
        .to_list()
    )
    assert rows[0]["parsed"].year == 2025
    assert rows[0]["parsed"].month == 12
