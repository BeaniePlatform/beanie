"""A name given as text is checked in a Frame: it must be a field of the model
or a column that an earlier step made (docs/frame/errors.md "Names"). A typo
raises QueryError with a hint instead of giving an empty group or an empty
column."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameSupplier(Document):
    name: str


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameSupplier, FrameProduct) as database:
        yield database


def frame():
    return FrameProduct.find().frame()


def pipeline(built):
    return built.get_aggregation_pipeline()


TEXT_VERBS = {
    "group_by": lambda f, n: f.group_by(n).agg(),
    "group_by keyword": lambda f, n: f.group_by(key=n).agg(),
    "sort": lambda f, n: f.sort(n),
    "sort minus": lambda f, n: f.sort("-" + n),
    "sort tuple": lambda f, n: f.sort((n, 1)),
    "select": lambda f, n: f.select(n),
    "drop": lambda f, n: f.drop(n),
    "drop_nulls": lambda f, n: f.drop_nulls(n),
    "unique": lambda f, n: f.unique(n),
    "explode": lambda f, n: f.explode(n),
    "join left_on": lambda f, n: f.join(FrameSupplier, left_on=n),
    "lookup left_on": lambda f, n: f.lookup(FrameSupplier, left_on=n),
    "rename": lambda f, n: f.rename(**{n: "other"}),
    "fill_null": lambda f, n: f.fill_null(**{n: 0}),
    "describe": lambda f, n: f.describe(n),
    "unpivot on": lambda f, n: f.unpivot([n]),
    "unpivot index": lambda f, n: f.unpivot(["price"], index=[n]),
    "time_bucket": lambda f, n: f.time_bucket(n, "day").agg(),
    "bucket": lambda f, n: f.bucket(n, auto=3).agg(),
    "pivot index": lambda f, n: f.pivot(index=n, on="name"),
    "pivot on": lambda f, n: f.pivot(index="name", on=n),
    "top": lambda f, n: f.top(n),
}


# the first stage that each verb makes of the name `category`
FIRST_STAGE = {
    "group_by": {"$group": {"_id": {"category": "$category"}}},
    "group_by keyword": {"$group": {"_id": {"key": "$category"}}},
    "sort": {"$sort": {"category": 1}},
    "sort minus": {"$sort": {"category": -1}},
    "sort tuple": {"$sort": {"category": 1}},
    "select": {"$project": {"category": 1}},
    "drop": {"$unset": ["category"]},
    "drop_nulls": {"$match": {"category": {"$ne": None}}},
    "unique": {
        "$group": {
            "_id": {"category": "$category"},
            "row": {"$first": "$$ROOT"},
        }
    },
    "explode": {"$unwind": "$category"},
    "join left_on": {
        "$lookup": {
            "from": "FrameSupplier",
            "localField": "category",
            "foreignField": "_id",
            "as": "framesupplier",
        }
    },
    "lookup left_on": {
        "$lookup": {
            "from": "FrameSupplier",
            "localField": "category",
            "foreignField": "_id",
            "as": "framesupplier",
        }
    },
    "rename": {"$set": {"other": "$category"}},
    "fill_null": {"$set": {"category": {"$ifNull": ["$category", 0]}}},
    "describe": {
        "$group": {
            "_id": None,
            "c0_count": {
                "$sum": {"$cond": [{"$gt": ["$category", None]}, 1, 0]}
            },
            "c0_nulls": {
                "$sum": {"$cond": [{"$gt": ["$category", None]}, 0, 1]}
            },
            "c0_mean": {"$avg": "$category"},
            "c0_std": {"$stdDevSamp": "$category"},
            "c0_min": {"$min": "$category"},
            "c0_max": {"$max": "$category"},
        }
    },
    "unpivot on": {
        "$set": {"_unpivot": [{"variable": "category", "value": "$category"}]}
    },
    "unpivot index": {
        "$set": {"_unpivot": [{"variable": "price", "value": "$price"}]}
    },
    "time_bucket": {
        "$group": {
            "_id": {
                "bucket": {
                    "$dateTrunc": {
                        "date": "$category",
                        "unit": "day",
                        "timezone": "UTC",
                    }
                }
            },
            "count": {"$sum": 1},
        }
    },
    "bucket": {
        "$bucketAuto": {
            "groupBy": "$category",
            "buckets": 3,
            "output": {"count": {"$sum": 1}},
        }
    },
    "pivot index": {
        "$group": {
            "_id": {"category": "$category", "name": "$name"},
            "value": {"$sum": 1},
        }
    },
    "pivot on": {
        "$group": {
            "_id": {"name": "$name", "category": "$category"},
            "value": {"$sum": 1},
        }
    },
    "top": {
        "$group": {"_id": {"category": "$category"}, "count": {"$sum": 1}}
    },
}


@pytest.mark.parametrize("verb", TEXT_VERBS)
def test_a_typo_is_refused_in_every_verb(database, verb):
    with pytest.raises(QueryError, match="catgory"):
        TEXT_VERBS[verb](frame(), "catgory")


@pytest.mark.parametrize("verb", TEXT_VERBS)
def test_a_real_name_is_accepted_in_every_verb(database, verb):
    built = TEXT_VERBS[verb](frame(), "category")
    assert built.get_aggregation_pipeline()[0] == FIRST_STAGE[verb]


def test_the_hint_names_the_closest_field(database):
    with pytest.raises(QueryError, match=r"did you mean 'category'"):
        frame().group_by("catgory")


def test_the_error_says_the_name_is_unknown(database):
    with pytest.raises(QueryError, match="not a field"):
        frame().group_by("zzz")


def test_a_column_of_with_columns_is_known(database):
    assert (
        frame().with_columns(total=FrameProduct.price * 2).sort("total")
    ).get_aggregation_pipeline() == [
        {"$set": {"total": {"$multiply": ["$price", 2]}}},
        {"$sort": {"total": 1}},
    ]


def test_a_column_of_select_is_known_and_the_others_are_gone(database):
    built = frame().select("name", cost=FrameProduct.price)
    built.sort("cost")
    with pytest.raises(QueryError):
        built.sort("category")


def test_the_columns_of_a_group_are_keys_and_agg_names(database):
    grouped = frame().group_by("category").agg(n=agg.Count())
    grouped.sort("n")
    grouped.sort("category")
    with pytest.raises(QueryError, match="nn"):
        grouped.sort("nn")
    with pytest.raises(QueryError):
        grouped.sort("price")


def test_a_keyword_key_name_is_a_column(database):
    grouped = frame().group_by(kind="category").agg(n=agg.Count())
    assert (grouped.sort("kind")).get_aggregation_pipeline() == [
        {"$group": {"_id": {"kind": "$category"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "kind": "$_id.kind", "n": "$n"}},
        {"$sort": {"kind": 1}},
    ]


def test_time_bucket_and_bucket_and_top_make_columns(database):
    # two equal `$sort` stages at the end of the first pipeline are the real
    # output: `agg()` of a time bucket sorts by the bucket by itself, and the
    # `sort("day")` of the user is a sort of its own after it, not merged
    assert (
        frame().time_bucket("price", "day", as_="day").agg().sort("day")
    ).get_aggregation_pipeline() == [
        {
            "$group": {
                "_id": {
                    "day": {
                        "$dateTrunc": {
                            "date": "$price",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                },
                "count": {"$sum": 1},
            }
        },
        {"$project": {"_id": 0, "day": "$_id.day", "count": "$count"}},
        {"$sort": {"day": 1}},
        {"$sort": {"day": 1}},
    ]
    assert (
        frame().bucket("price", auto=2).agg().sort("bucket_min")
    ).get_aggregation_pipeline() == [
        {
            "$bucketAuto": {
                "groupBy": "$price",
                "buckets": 2,
                "output": {"count": {"$sum": 1}},
            }
        },
        {
            "$project": {
                "_id": 0,
                "bucket_min": "$_id.min",
                "bucket_max": "$_id.max",
                "count": "$count",
            }
        },
        {"$sort": {"bucket_min": 1}},
    ]
    assert (
        frame().bucket("price", boundaries=[0, 10]).agg().sort("bucket")
    ).get_aggregation_pipeline() == [
        {
            "$bucket": {
                "groupBy": "$price",
                "boundaries": [0, 10],
                "output": {"count": {"$sum": 1}},
            }
        },
        {"$project": {"_id": 0, "bucket": "$_id", "count": "$count"}},
        {"$sort": {"bucket": 1}},
    ]
    assert (
        frame().top("category", as_="times").sort("times")
    ).get_aggregation_pipeline() == [
        {"$group": {"_id": {"category": "$category"}, "times": {"$sum": 1}}},
        {
            "$project": {
                "_id": 0,
                "category": "$_id.category",
                "times": "$times",
            }
        },
        {"$sort": {"times": -1, "category": 1}},
        {"$limit": 10},
        {"$sort": {"times": 1}},
    ]


def test_count_makes_its_column(database):
    counted = frame().count("n")
    counted.sort("n")
    with pytest.raises(QueryError):
        counted.sort("count")


def test_describe_makes_the_columns_of_its_statistics(database):
    described = frame().describe("price")
    by_column = described.sort("column").get_aggregation_pipeline()
    assert by_column[-1] == {"$sort": {"column": 1}}
    by_mean = described.sort("mean").get_aggregation_pipeline()
    assert by_mean[-1] == {"$sort": {"mean": 1}}


def test_unpivot_makes_the_variable_and_value_columns(database):
    out = frame().unpivot(["price"], index=["name"], value_name="v")
    out.sort("v")
    out.sort("variable")
    out.sort("name")
    with pytest.raises(QueryError):
        out.sort("category")


def test_rename_moves_the_name(database):
    out = frame().rename(price="cost")
    out.sort("cost")
    with pytest.raises(QueryError):
        out.sort("price")


def test_join_and_lookup_make_their_field(database):
    joined = frame().join(FrameSupplier, left_on=FrameProduct.supplier_id)
    assert (joined.sort("framesupplier.name")).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "supplier_id",
                "foreignField": "_id",
                "as": "framesupplier",
            }
        },
        {
            "$unwind": {
                "path": "$framesupplier",
                "preserveNullAndEmptyArrays": False,
            }
        },
        {"$sort": {"framesupplier.name": 1}},
    ]
    looked = frame().lookup(FrameSupplier, left_on="supplier_id", as_="sup")
    assert (looked.sort("sup")).get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "supplier_id",
                "foreignField": "_id",
                "as": "sup",
            }
        },
        {"$sort": {"sup": 1}},
    ]


def test_explode_makes_the_index_column(database):
    assert (
        frame().explode("name", index="pos").sort("pos")
    ).get_aggregation_pipeline() == [
        {
            "$unwind": {
                "path": "$name",
                "preserveNullAndEmptyArrays": False,
                "includeArrayIndex": "pos",
            }
        },
        {"$sort": {"pos": 1}},
    ]


def test_pivot_columns_are_not_known(database):
    out = frame().pivot(index="category", on="name")
    assert (out.sort("anything")).get_aggregation_pipeline() == [
        {
            "$group": {
                "_id": {"category": "$category", "name": "$name"},
                "value": {"$sum": 1},
            }
        },
        {
            "$project": {
                "_id": 0,
                "category": "$_id.category",
                "name": "$_id.name",
                "value": "$value",
            }
        },
        {
            "$group": {
                "_id": "$category",
                "pairs": {
                    "$push": {
                        "k": {"$ifNull": [{"$toString": "$name"}, "(none)"]},
                        "v": "$value",
                    }
                },
            }
        },
        {
            "$replaceWith": {
                "$mergeObjects": [
                    {"$arrayToObject": "$pairs"},
                    {"category": "$_id"},
                ]
            }
        },
        {"$sort": {"category": 1}},
        {"$sort": {"anything": 1}},
    ]


def test_after_concat_and_raw_stage_the_check_is_off(database):
    assert (
        frame().concat(FrameSupplier).sort("anything")
    ).get_aggregation_pipeline() == [
        {"$unionWith": "FrameSupplier"},
        {"$sort": {"anything": 1}},
    ]
    assert (
        frame().raw_stage({"$set": {"z": 1}}).sort("z")
    ).get_aggregation_pipeline() == [{"$set": {"z": 1}}, {"$sort": {"z": 1}}]


def test_facet_makes_its_branch_names(database):
    out = frame().facet(total=lambda f: f.count("n"))
    out.sort("total")
    with pytest.raises(QueryError):
        out.sort("n")


def test_id_is_known_by_its_stored_name_only(database):
    """`id` as a text is the Python name of the field; the column is `_id`."""
    frame().sort("_id")
    frame().sort(FrameProduct.id)
    with pytest.raises(QueryError, match="_id"):
        frame().sort("id")


def test_a_dollar_path_is_refused(database):
    with pytest.raises(QueryError, match=r"\$") as caught:
        frame().group_by("$name")
    assert caught.value.beanie_hint


def test_filter_text_keys_are_checked(database):
    # the keys of a dictionary are checked too
    with pytest.raises(QueryError):
        frame().filter({"anything": 1})
