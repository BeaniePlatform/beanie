"""The text input of accumulators and agg functions is checked
(docs/frame/errors.md "Names").

`agg.Sum("totl")` and `agg.Upper("statuss")` used to build, and the pipeline
answered 0 or an empty text. Now a name that is not a field of the model, or a
column of an earlier step, raises QueryError with a hint, as in every other
step."""

import datetime
import json

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document, agg
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameSupplier(Document):
    name: str


class FrameCustomer(BaseModel):
    country: str
    tier: str


class FrameItem(BaseModel):
    sku: str
    qty: int
    price: float


class FrameOrder(Document):
    customer: FrameCustomer
    items: list[FrameItem]
    placed: datetime.datetime | None = None


class FrameFree(Document):
    """A model that takes any field, so its names are not known."""

    model_config = ConfigDict(extra="allow")

    text: str = ""


class FrameAll(Document):
    """One field of every kind a Frame function reads."""

    model_config = ConfigDict(populate_by_name=True)

    text: str = ""
    other_text: str = ""
    num: float = 0.0
    other_num: float = 0.0
    when: datetime.datetime | None = None
    other_when: datetime.datetime | None = None
    numbers: list[int] = []
    renamed: str = Field("", alias="legacy_name")
    customer: FrameCustomer | None = None


A, B = "text", "other_text"


TYPO_A, TYPO_B = "texxt", "other_txt"


@pytest.fixture
async def database():
    async with init(
        FrameSupplier, FrameOrder, FrameFree, FrameAll
    ) as database:
        yield database


def frame():
    return FrameAll.find().frame()


def plain(built):
    """The pipeline as plain data (a field object equals anything)."""
    return json.loads(json.dumps(built.get_aggregation_pipeline()))


EXPRESSIONS = {
    "Abs": lambda a, b: agg.Abs(a),
    "ArraySum": lambda a, b: agg.ArraySum(a),
    "At": lambda a, b: agg.At(a, 0),
    "Cast": lambda a, b: agg.Cast(a, "int"),
    "Ceil": lambda a, b: agg.Ceil(a),
    "Clip": lambda a, b: agg.Clip(a, low=0, high=10),
    "Coalesce": lambda a, b: agg.Coalesce(a, agg.Col(b)),
    "Col": lambda a, b: agg.Col(a),
    "Concat": lambda a, b: agg.Concat(agg.Col(a), "-", agg.Col(b)),
    "Contains": lambda a, b: agg.Contains(a, "x"),
    "DateAdd": lambda a, b: agg.DateAdd(a, agg.Col(b), "day"),
    "DateDiff": lambda a, b: agg.DateDiff(a, b, "day"),
    "DateTrunc": lambda a, b: agg.DateTrunc(a, "day"),
    "Day": lambda a, b: agg.Day(a),
    "EndsWith": lambda a, b: agg.EndsWith(a, "x"),
    "Floor": lambda a, b: agg.Floor(a),
    "FormatDate": lambda a, b: agg.FormatDate(a),
    "Greatest": lambda a, b: agg.Greatest(a, agg.Col(b)),
    "Hour": lambda a, b: agg.Hour(a),
    "IsNull": lambda a, b: agg.IsNull(a),
    "Least": lambda a, b: agg.Least(a, agg.Col(b)),
    "Length": lambda a, b: agg.Length(a),
    "Lower": lambda a, b: agg.Lower(a),
    "Minute": lambda a, b: agg.Minute(a),
    "Mod": lambda a, b: agg.Mod(a, agg.Col(b)),
    "Month": lambda a, b: agg.Month(a),
    "NotNull": lambda a, b: agg.NotNull(a),
    "ParseDate": lambda a, b: agg.ParseDate(a),
    "Pow": lambda a, b: agg.Pow(a, agg.Col(b)),
    "ReplaceAll": lambda a, b: agg.ReplaceAll(a, "a", "b"),
    "Round": lambda a, b: agg.Round(a),
    "Second": lambda a, b: agg.Second(a),
    "Size": lambda a, b: agg.Size(a),
    "Slice": lambda a, b: agg.Slice(a, 0, 1),
    "Split": lambda a, b: agg.Split(a, ","),
    "Sqrt": lambda a, b: agg.Sqrt(a),
    "StartsWith": lambda a, b: agg.StartsWith(a, "x"),
    "Strip": lambda a, b: agg.Strip(a),
    "Type": lambda a, b: agg.Type(a),
    "Upper": lambda a, b: agg.Upper(a),
    "Weekday": lambda a, b: agg.Weekday(a),
    "When": lambda a, b: agg.When(agg.Col(a) > 1, agg.Col(b), agg.Col(a)),
    "Year": lambda a, b: agg.Year(a),
}


# the second name is read by these (the others take a value in that slot)
SECOND = {
    "Coalesce",
    "Concat",
    "DateAdd",
    "DateDiff",
    "Greatest",
    "Least",
    "Mod",
    "Pow",
    "When",
}


EXPRESSION_PLACES = {
    "with_columns": lambda f, e: f.with_columns(x=e),
    "select": lambda f, e: f.select(x=e),
    "fill_null": lambda f, e: f.fill_null(text=e),
    "group key": lambda f, e: f.group_by(k=e),
    "filter": lambda f, e: f.filter(e),
    "arithmetic": lambda f, e: f.with_columns(x=e + 1),
    "inside When": lambda f, e: f.with_columns(x=agg.When(e, 1, 0)),
    "facet": lambda f, e: f.facet(x=lambda g: g.with_columns(y=e).count()),
}


@pytest.mark.parametrize("name", EXPRESSIONS)
def test_an_expression_with_real_names_builds_everywhere(database, name):
    for place, put in EXPRESSION_PLACES.items():
        try:
            put(frame(), EXPRESSIONS[name](A, B))
        except QueryError as error:
            pytest.fail(f"{name} in {place}: {error}")


@pytest.mark.parametrize("name", EXPRESSIONS)
def test_an_expression_with_a_typo_is_refused_everywhere(database, name):
    for place, put in EXPRESSION_PLACES.items():
        with pytest.raises(QueryError, match=TYPO_A) as caught:
            put(frame(), EXPRESSIONS[name](TYPO_A, B))
        assert "did you mean 'text'" in str(caught.value), (name, place)


@pytest.mark.parametrize("name", sorted(SECOND))
def test_a_typo_in_the_second_field_is_refused_too(database, name):
    for put in EXPRESSION_PLACES.values():
        with pytest.raises(QueryError, match=TYPO_B):
            put(frame(), EXPRESSIONS[name](A, TYPO_B))


ACCUMULATORS = {
    "AddToSet": agg.AddToSet,
    "Avg": agg.Avg,
    "Corr": lambda name: agg.Corr(name, B),
    "CountDistinct": agg.CountDistinct,
    "Cov": lambda name: agg.Cov(name, B),
    "CovPop": lambda name: agg.CovPop(name, B),
    "First": agg.First,
    "Last": agg.Last,
    "Max": agg.Max,
    # the approximate form: it has the window forms; the exact one has none
    "Median": lambda name: agg.Median(name, approximate=True),
    "Min": agg.Min,
    "Push": agg.Push,
    "Quantile": lambda name: agg.Quantile(name, 0.5),
    "Std": agg.Std,
    "StdPop": agg.StdPop,
    "Sum": agg.Sum,
}


GROUP_PLACES = {
    "group_by key": lambda f, x: f.group_by("text").agg(x=x),
    "group_by all": lambda f, x: f.group_by().agg(x=x),
    "group_by two": lambda f, x: f.group_by("text", "other_text").agg(
        x=x, n=agg.Count()
    ),
    "bucket": lambda f, x: f.bucket(FrameAll.num, boundaries=[0, 1, 2]).agg(
        x=x
    ),
    "time_bucket": lambda f, x: f.time_bucket("when", "day").agg(x=x),
    "pivot": lambda f, x: f.pivot(index="text", on="other_text", value=x),
    "facet": lambda f, x: f.facet(x=lambda g: g.group_by("text").agg(x=x)),
}


WINDOW_PLACES = {
    "over all": lambda f, x: f.with_columns(
        x=x.over(sort="when", window="all")
    ),
    "over running": lambda f, x: f.with_columns(
        x=x.over(sort="when", window="running")
    ),
    "over partition": lambda f, x: f.with_columns(
        x=x.over(sort="when", partition_by="text", window=agg.Rows(-1, 0))
    ),
}


def places_of(name):
    # CountDistinct and Corr have no window form, MongoDB has no operator
    return (
        GROUP_PLACES
        if name in ("CountDistinct", "Corr")
        else {
            **GROUP_PLACES,
            **WINDOW_PLACES,
        }
    )


@pytest.mark.parametrize("name", ACCUMULATORS)
def test_an_accumulator_with_a_real_name_builds_everywhere(database, name):
    for place, put in places_of(name).items():
        try:
            put(frame(), ACCUMULATORS[name](A))
        except QueryError as error:
            pytest.fail(f"{name} in {place}: {error}")


@pytest.mark.parametrize("name", ACCUMULATORS)
def test_an_accumulator_with_a_typo_is_refused_everywhere(database, name):
    for place, put in places_of(name).items():
        with pytest.raises(QueryError, match=TYPO_A) as caught:
            put(frame(), ACCUMULATORS[name](TYPO_A))
        assert "did you mean 'text'" in str(caught.value), (name, place)


def test_count_distinct_has_its_own_window_error(database):
    with pytest.raises(QueryError, match="no window form"):
        agg.CountDistinct(A).over(window="all")


WINDOWS = {
    "Shift": lambda name: agg.Shift(name, -1),
    "ExpMovingAvg": lambda name: agg.ExpMovingAvg(name, n=3),
}


@pytest.mark.parametrize("name", WINDOWS)
def test_a_window_function_with_a_real_name_builds(database, name):
    plain = frame().with_columns(x=WINDOWS[name](A).over(sort="when"))
    window = plain.get_aggregation_pipeline()[0]["$setWindowFields"]
    assert window["sortBy"] == {"when": 1}
    assert "partitionBy" not in window
    assert list(window["output"]) == ["x"]
    partitioned = frame().with_columns(
        x=WINDOWS[name](A).over(sort="when", partition_by="other_text")
    )
    window = partitioned.get_aggregation_pipeline()[0]["$setWindowFields"]
    assert window["partitionBy"] == "$other_text"
    assert window["sortBy"] == {"when": 1}


@pytest.mark.parametrize("name", WINDOWS)
def test_a_window_function_with_a_typo_is_refused(database, name):
    with pytest.raises(QueryError, match=TYPO_A):
        frame().with_columns(x=WINDOWS[name](TYPO_A).over(sort="when"))


@pytest.mark.parametrize("make", [agg.Rank, agg.DenseRank, agg.RowNumber])
def test_a_ranking_has_no_input_to_check(database, make):
    stages = frame().with_columns(x=make().over(sort="when"))
    window = stages.get_aggregation_pipeline()[0]["$setWindowFields"]
    assert window["sortBy"] == {"when": 1}
    assert list(window["output"]) == ["x"]


NOT_A_FIELD_INPUT = {
    # the base class, and results of `.over`
    "Accumulator": "base class",
    "Expression": "root base class",
    "AggExpr": "base class of the expression functions; wraps a ready MongoDB expression",
    "WindowExpr": "result of over()",
    # no input at all
    "Count": "counts rows",
    "Rank": "ranking, the sort is checked",
    "DenseRank": "ranking, the sort is checked",
    "RowNumber": "ranking, the sort is checked",
    # bounds of a window, not fields
    "Range": "window bounds",
    "Rows": "window bounds",
    # take a value, or an operator and its own arguments
    "Lit": "a value",
    "Op": "tested below",
    "sort_spec": "not an expression",
}


def test_every_public_name_of_agg_is_in_the_matrix():
    covered = (
        set(EXPRESSIONS)
        | set(ACCUMULATORS)
        | set(WINDOWS)
        | set(NOT_A_FIELD_INPUT)
    )
    assert set(agg.__all__) == covered, (
        "a new name in beanie.agg needs a row in this matrix: "
        f"{sorted(set(agg.__all__) ^ covered)}"
    )


def test_col_with_a_real_name_and_a_typo(database):
    frame().with_columns(x=agg.Col("text"))
    with pytest.raises(QueryError, match="did you mean 'text'"):
        frame().with_columns(x=agg.Col("texxt"))


def test_arithmetic_of_columns_checks_both_sides(database):
    frame().with_columns(x=agg.Col("num") + agg.Col("other_num"))
    with pytest.raises(QueryError, match="nuum"):
        frame().with_columns(x=agg.Col("nuum") + agg.Col("other_num"))
    with pytest.raises(QueryError, match="other_nu"):
        frame().with_columns(x=agg.Col("num") * agg.Col("other_nu"))


def test_model_attributes_are_always_real(database):
    built = frame().with_columns(
        x=FrameAll.num * 2,
        y=FrameAll.num + FrameAll.other_num,
        z=agg.Upper(FrameAll.text),
    )
    assert plain(built) == [
        {
            "$set": {
                "x": {"$multiply": ["$num", 2]},
                "y": {"$add": ["$num", "$other_num"]},
                "z": {"$toUpper": "$text"},
            }
        }
    ]


def test_a_model_attribute_is_the_stored_field_not_a_text_path(database):
    built = frame().with_columns(
        plain_name=FrameAll.renamed, upper=agg.Upper(FrameAll.renamed)
    )
    assert plain(built) == [
        {
            "$set": {
                "plain_name": "$legacy_name",
                "upper": {"$toUpper": "$legacy_name"},
            }
        }
    ]


def test_a_nested_text_path_is_not_checked(database):
    # a text path is not checked
    assert (
        frame().with_columns(x=agg.Col("customer.country"))
    ).get_aggregation_pipeline() == [{"$set": {"x": "$customer.country"}}]
    assert (
        frame().with_columns(x=agg.Col("customer.countri"))
    ).get_aggregation_pipeline() == [{"$set": {"x": "$customer.countri"}}]


def test_a_name_with_an_alias_works_by_the_stored_name_and_the_field(database):
    """The Python name as a text is refused (it reads a field the rows do not
    have); the stored name and the field itself work."""
    frame().with_columns(
        x=agg.Upper(FrameAll.renamed), y=agg.Upper("legacy_name")
    )
    with pytest.raises(QueryError, match="legacy_name"):
        frame().with_columns(x=agg.Upper("renamed"))


def test_a_list_index_in_a_path_passes(database):
    assert (
        frame().with_columns(x=agg.Col("numbers.0"))
    ).get_aggregation_pipeline() == [{"$set": {"x": "$numbers.0"}}]


def test_the_error_says_what_is_wrong_and_the_closest_name(database):
    with pytest.raises(QueryError) as caught:
        frame().group_by("text").agg(total=agg.Sum("nuum"))
    text = str(caught.value)
    assert "'nuum'" in text
    assert "not a field of the model" in text
    assert "did you mean 'num'" in text


def test_a_text_value_with_a_dollar_is_data(database):
    assert (frame().with_columns(x="$5")).get_aggregation_pipeline() == [
        {"$set": {"x": {"$literal": "$5"}}}
    ]
    assert (frame().with_columns(x="$$ROOT")).get_aggregation_pipeline() == [
        {"$set": {"x": {"$literal": "$$ROOT"}}}
    ]
    assert (frame().select(x="$not_a_field")).get_aggregation_pipeline() == [
        {"$project": {"x": {"$literal": "$not_a_field"}}}
    ]
    assert (
        frame().fill_null(text="$whatever")
    ).get_aggregation_pipeline() == [
        {"$set": {"text": {"$ifNull": ["$text", {"$literal": "$whatever"}]}}}
    ]


def test_lit_keeps_its_text_as_data(database):
    assert (
        frame().with_columns(x=agg.Lit("$zzz"))
    ).get_aggregation_pipeline() == [{"$set": {"x": {"$literal": "$zzz"}}}]
    assert (
        frame().with_columns(x=agg.Concat(agg.Col("text"), agg.Lit("$zzz")))
    ).get_aggregation_pipeline() == [
        {"$set": {"x": {"$concat": ["$text", {"$literal": "$zzz"}]}}}
    ]


def test_a_text_in_a_value_slot_is_a_text_not_a_field(database):
    # a model field would be read, a text is written; Least/Greatest read all
    # arguments as field references (pass Lit(...) for a literal string)
    assert (
        frame().with_columns(
            a=agg.Coalesce("text", "nothing_like_a_field"),
            b=agg.Greatest("num", agg.Lit("nothing_like_a_field")),
            c=agg.Concat("hello", "-", "world"),
            d=agg.Mod("num", 2),
        )
    ).get_aggregation_pipeline() == [
        {
            "$set": {
                "a": {"$ifNull": ["$text", "nothing_like_a_field"]},
                "b": {"$max": ["$num", {"$literal": "nothing_like_a_field"}]},
                "c": {"$concat": ["hello", "-", "world"]},
                "d": {"$mod": ["$num", 2]},
            }
        }
    ]
    with pytest.raises(QueryError, match="nothing_like_a_field"):
        frame().with_columns(b=agg.Greatest("num", "nothing_like_a_field"))


def test_replace_and_contains_take_texts_that_look_like_fields(database):
    assert (
        frame().with_columns(
            a=agg.ReplaceAll("text", "num", "other_num"),
            b=agg.Contains("text", "other_text"),
            c=agg.StartsWith("text", "not_a_field"),
            d=agg.Split("text", "$"),
        )
    ).get_aggregation_pipeline() == [
        {
            "$set": {
                "a": {
                    "$replaceAll": {
                        "input": "$text",
                        "find": "num",
                        "replacement": "other_num",
                    }
                },
                "b": {
                    "$regexMatch": {"input": "$text", "regex": "other_text"}
                },
                "c": {
                    "$regexMatch": {"input": "$text", "regex": "^not_a_field"}
                },
                "d": {"$split": ["$text", {"$literal": "$"}]},
            }
        }
    ]


def test_op_is_an_exit_for_operators_that_beanie_agg_lacks(database):
    frame().with_columns(x=agg.Op("$toUpper", agg.Col("text")))
    with pytest.raises(QueryError, match="texxt"):
        frame().with_columns(x=agg.Op("$toUpper", agg.Col("texxt")))


def test_op_with_text_arguments_reads_them_as_data(database):
    built = frame().with_columns(x=agg.Op("$concat", "$not_a_field", "x"))
    assert "$literal" in json.dumps(plain(built))


def test_variables_of_map_and_filter_are_not_fields(database):
    # written by hand, `$$` is a variable of the operator
    built = frame().raw_stage(
        {
            "$set": {
                "x": {
                    "$map": {
                        "input": "$numbers",
                        "as": "n",
                        "in": {"$add": ["$$n", 1]},
                    }
                }
            }
        }
    )
    assert plain(built)[0]["$set"]["x"]["$map"]["as"] == "n"


def test_unknown_columns_are_not_checked(database):
    steps = {
        "raw_stage": lambda f: f.raw_stage({"$match": {}}),
        "concat": lambda f: f.concat(FrameAll),
        "pivot": lambda f: f.pivot(index="text", on="other_text"),
    }
    uses = [
        lambda f: f.with_columns(x=agg.Upper("whatever")),
        lambda f: f.with_columns(y=agg.Col("anything.at.all")),
        lambda f: f.group_by().agg(z=agg.Sum("no_such")),
        lambda f: f.filter(agg.Col("nothing") > 1),
    ]
    for step, make in steps.items():
        for use in uses:
            try:
                use(make(frame()))  # a Frame changes, so one for each use
            except QueryError as error:
                pytest.fail(f"after {step}: {error}")


def test_a_model_that_takes_any_field_is_not_checked(database):
    def free():
        return FrameFree.find().frame()

    assert (
        free().with_columns(x=agg.Upper("whatever"))
    ).get_aggregation_pipeline() == [
        {"$set": {"x": {"$toUpper": "$whatever"}}}
    ]
    assert (
        free().group_by("whatever").agg(z=agg.Sum("no_such"))
    ).get_aggregation_pipeline() == [
        {
            "$group": {
                "_id": {"whatever": "$whatever"},
                "z": {"$sum": "$no_such"},
            }
        },
        {"$project": {"_id": 0, "whatever": "$_id.whatever", "z": "$z"}},
    ]
    assert (
        free().with_columns(w=agg.Rank().over(sort="no_such"))
    ).get_aggregation_pipeline() == [
        {
            "$setWindowFields": {
                "sortBy": {"no_such": 1},
                "output": {"w": {"$rank": {}}},
            }
        }
    ]


def test_a_column_made_by_the_same_step_is_not_there_yet(database):
    with pytest.raises(QueryError, match="made by this same step") as caught:
        frame().with_columns(a=agg.Col("text"), b=agg.Upper("a"))
    assert "'a'" in str(caught.value)


def test_select_checks_a_text_input_the_same_way(database):
    with pytest.raises(QueryError, match="made by this same step"):
        frame().select(a=agg.Col("text"), b=agg.Upper("a"))


def test_a_window_in_a_step_checks_a_text_input_the_same_way(database):
    with pytest.raises(QueryError, match="made by this same step"):
        frame().with_columns(
            a=agg.Col("num"), s=agg.Sum("a").over(window="all")
        )
    with pytest.raises(QueryError, match="made by this same step"):
        frame().with_columns(a=agg.Col("num"), r=agg.Rank().over(sort="a"))
    with pytest.raises(QueryError, match="made by this same step"):
        frame().with_columns(
            w=agg.Rank().over(sort="when"),
            v=agg.Sum("w").over(window="all"),
        )


def test_the_next_step_can_use_it(database):
    built = (
        frame().with_columns(a=agg.Col("text")).with_columns(b=agg.Upper("a"))
    )
    assert len(plain(built)) == 2


def test_a_name_that_is_a_field_and_made_again_reads_the_field(database):
    # `text` is a field of the model, so reading it in the same step is fine
    assert (
        frame().with_columns(text=agg.Upper("text"))
    ).get_aggregation_pipeline() == [{"$set": {"text": {"$toUpper": "$text"}}}]
    assert (
        frame().with_columns(num=agg.Col("num") * 2, other=agg.Col("num") + 1)
    ).get_aggregation_pipeline() == [
        {
            "$set": {
                "num": {"$multiply": ["$num", 2]},
                "other": {"$add": ["$num", 1]},
            }
        }
    ]


STATES = {
    "with_columns": (
        lambda f: f.with_columns(made=agg.Col("text")),
        ["made", "text", "num"],
        [],
    ),
    "select": (
        lambda f: f.select("text", made=agg.Col("num")),
        ["text", "made"],
        ["num"],
    ),
    "group_by agg": (
        lambda f: f.group_by("text").agg(n=agg.Count(), s=agg.Sum("num")),
        ["text", "n", "s"],
        ["num", "other_text"],
    ),
    "group_by keyword": (
        lambda f: f.group_by(k=agg.Upper("text")).agg(n=agg.Count()),
        ["k", "n"],
        ["text"],
    ),
    "count": (lambda f: f.count(), ["count"], ["text", "num"]),
    "count named": (lambda f: f.count("how_many"), ["how_many"], ["count"]),
    "rename": (
        lambda f: f.rename(text="label"),
        ["label", "num"],
        ["text"],
    ),
    "drop": (lambda f: f.drop("num"), ["text"], ["num"]),
    "time_bucket": (
        lambda f: f.time_bucket("when", "day").agg(n=agg.Count()),
        ["bucket", "n"],
        ["when", "text"],
    ),
    "top": (
        lambda f: f.top("text", n=3),
        ["text", "count"],
        ["num"],
    ),
    "bucket": (
        lambda f: f.bucket(FrameAll.num, boundaries=[0, 1, 2]).agg(
            n=agg.Count()
        ),
        ["bucket", "n"],
        ["num"],
    ),
    "join": (
        lambda f: f.join(
            FrameSupplier, left_on="text", right_on="name", as_="sup"
        ),
        ["sup", "sup.name", "text"],
        [],
    ),
    "lookup": (
        lambda f: f.lookup(
            FrameSupplier, left_on="text", right_on="name", as_="sups"
        ),
        ["sups", "text"],
        [],
    ),
    "explode": (lambda f: f.explode("numbers"), ["numbers", "text"], []),
    "unique": (lambda f: f.unique("text"), ["text", "num"], []),
    "sort limit skip": (
        lambda f: f.sort("text").limit(5).skip(1),
        ["text", "num"],
        [],
    ),
    "filter": (lambda f: f.filter({"text": "a"}), ["text", "num"], []),
    "forward_fill": (
        lambda f: f.forward_fill("num", sort="when"),
        ["text", "num"],
        [],
    ),
    "densify": (
        lambda f: f.densify("num", step=1),
        ["text", "num"],
        [],
    ),
    "fill_null": (lambda f: f.fill_null(text="none"), ["text", "num"], []),
    "window column": (
        lambda f: f.with_columns(r=agg.Rank().over(sort="num")),
        ["r", "num"],
        [],
    ),
}


@pytest.mark.parametrize("state", STATES)
def test_a_name_that_the_step_leaves_is_valid(database, state):
    step, valid, _ = STATES[state]
    uses = [
        lambda f, name: f.with_columns(check_a=agg.Upper(name)),
        lambda f, name: f.group_by().agg(check_b=agg.Sum(name)),
        lambda f, name: f.filter(agg.Col(name) > 1),
        lambda f, name: f.with_columns(
            check_c=agg.Sum(name).over(sort=name, window="running")
        ),
    ]
    for name in valid:
        for use in uses:
            try:
                use(step(frame()), name)  # a Frame changes: one for each use
            except QueryError as error:
                pytest.fail(f"after {state}, {name!r}: {error}")


@pytest.mark.parametrize("state", STATES)
def test_a_name_that_the_step_removed_is_refused(database, state):
    step, _, gone = STATES[state]
    uses = [
        lambda f, name: f.with_columns(check=agg.Upper(name)),
        lambda f, name: f.group_by().agg(check=agg.Sum(name)),
        lambda f, name: f.filter(agg.Col(name) > 1),
        lambda f, name: f.with_columns(check=agg.Sum(name).over(window="all")),
    ]
    for name in gone:
        for use in uses:
            with pytest.raises(QueryError, match="is not a field"):
                use(step(frame()), name)


def test_join_makes_its_name_known_before_the_nested_part(database):
    built = frame().join(
        FrameSupplier, left_on="text", right_on="name", as_="sup"
    )
    assert (
        built.with_columns(x=agg.Col("sup.name"))
    ).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "text",
                "foreignField": "name",
                "as": "sup",
            }
        },
        {"$unwind": {"path": "$sup", "preserveNullAndEmptyArrays": False}},
        {"$set": {"x": "$sup.name"}},
    ]
    assert (
        built.group_by("sup.name").agg(n=agg.Count())
    ).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "text",
                "foreignField": "name",
                "as": "sup",
            }
        },
        {"$unwind": {"path": "$sup", "preserveNullAndEmptyArrays": False}},
        {"$group": {"_id": {"name": "$sup.name"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "name": "$_id.name", "n": "$n"}},
    ]


def test_a_name_used_before_the_join_that_makes_it_is_refused(database):
    with pytest.raises(QueryError, match="sup"):
        frame().with_columns(x=agg.Col("sup.name"))


def test_the_check_does_not_change_the_pipeline(database):
    built = (
        frame()
        .with_columns(up=agg.Upper("text"), twice=FrameAll.num * 2)
        .group_by("up")
        .agg(
            total=agg.Sum("twice"),
            n=agg.Count(),
            first=agg.First("other_text"),
        )
        .filter({"n": {"$gt": 1}})
        .sort("-total")
    )
    assert plain(built) == [
        {
            "$set": {
                "up": {"$toUpper": "$text"},
                "twice": {"$multiply": ["$num", 2]},
            }
        },
        {
            "$group": {
                "_id": {"up": "$up"},
                "total": {"$sum": "$twice"},
                "n": {"$sum": 1},
                "first": {"$first": "$other_text"},
            }
        },
        {
            "$project": {
                "_id": 0,
                "up": "$_id.up",
                "total": "$total",
                "n": "$n",
                "first": "$first",
            }
        },
        {"$match": {"n": {"$gt": 1}}},
        {"$sort": {"total": -1}},
    ]


def test_a_window_pipeline_is_unchanged(database):
    built = frame().with_columns(
        r=agg.Sum("num").over(
            sort="when", partition_by="text", window="running"
        )
    )
    assert plain(built) == [
        {
            "$setWindowFields": {
                "partitionBy": "$text",
                "sortBy": {"when": 1},
                "output": {
                    "r": {
                        "$sum": "$num",
                        "window": {"documents": ["unbounded", "current"]},
                    }
                },
            }
        }
    ]


def test_a_model_of_other_names_is_checked_with_its_own_fields(database):
    built = FrameOrder.find().frame()
    built.with_columns(x=agg.Size("items"))
    built.group_by("customer.country").agg(n=agg.Sum("items.qty"))
    with pytest.raises(QueryError, match="itms"):
        built.with_columns(x=agg.Size("itms"))
    with pytest.raises(QueryError, match="'text' is not a field"):
        built.with_columns(x=agg.Size("text"))
