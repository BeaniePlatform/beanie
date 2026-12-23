"""A text that is the Python name of a field with an alias (`renamed`, stored as
`legacy_name`), or `id` (stored as `_id`), is not a column of a result. It was
accepted and sent to the database as written, so `select("renamed")` gave rows
without the field, `group_by("renamed")` one row with None and
`filter({"renamed": 1})` an empty result, with no error. Every step that takes
a name refuses it with one wording and a hint that names the stored name. The
field itself (`FrameAll.renamed`) and the stored name work. Dict keys of
`find()` are another matter: they are not checked."""

import datetime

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


class Revised(Document):
    first_total: int
    second_total: int

    class Settings:
        use_revision = True
        use_state_management = True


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


SPARE = {"renamed": "legacy_name", "id": "_id"}


@pytest.fixture
async def database():
    async with init(FrameSupplier, FrameAll, Revised) as database:
        yield database


def frame():
    return FrameAll.find().frame()


def plan(built):
    return built.get_aggregation_pipeline()


VERBS = {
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
    "rename": lambda f, n: f.rename(**{n: "other"}),
    "fill_null": lambda f, n: f.fill_null(**{n: 0}),
    "describe": lambda f, n: f.describe(n),
    "unpivot on": lambda f, n: f.unpivot([n]),
    "unpivot index": lambda f, n: f.unpivot(["num"], index=[n]),
    "time_bucket": lambda f, n: f.time_bucket(n, "day").agg(),
    "bucket": lambda f, n: f.bucket(n, auto=3).agg(),
    "pivot index": lambda f, n: f.pivot(index=n, on="text"),
    "pivot on": lambda f, n: f.pivot(index="text", on=n),
    "top": lambda f, n: f.top(n),
    "filter key": lambda f, n: f.filter({n: 1}),
    "expression": lambda f, n: f.with_columns(x=agg.Col(n)),
    "accumulator": lambda f, n: f.group_by("text").agg(t=agg.Sum(n)),
}


# the first stage of each verb for the two stored names (`legacy_name`, `_id`)
FIRST_STAGE = {
    "group_by": {
        "legacy_name": {"$group": {"_id": {"legacy_name": "$legacy_name"}}},
        "_id": {"$group": {"_id": {"_id": "$_id"}}},
    },
    "group_by keyword": {
        "legacy_name": {"$group": {"_id": {"key": "$legacy_name"}}},
        "_id": {"$group": {"_id": {"key": "$_id"}}},
    },
    "sort": {
        "legacy_name": {"$sort": {"legacy_name": 1}},
        "_id": {"$sort": {"_id": 1}},
    },
    "sort minus": {
        "legacy_name": {"$sort": {"legacy_name": -1}},
        "_id": {"$sort": {"_id": -1}},
    },
    "sort tuple": {
        "legacy_name": {"$sort": {"legacy_name": 1}},
        "_id": {"$sort": {"_id": 1}},
    },
    "select": {
        "legacy_name": {"$project": {"legacy_name": 1}},
        "_id": {"$project": {"_id": 1}},
    },
    "drop": {
        "legacy_name": {"$unset": ["legacy_name"]},
        "_id": {"$unset": ["_id"]},
    },
    "drop_nulls": {
        "legacy_name": {"$match": {"legacy_name": {"$ne": None}}},
        "_id": {"$match": {"_id": {"$ne": None}}},
    },
    "unique": {
        "legacy_name": {
            "$group": {
                "_id": {"legacy_name": "$legacy_name"},
                "row": {"$first": "$$ROOT"},
            }
        },
        "_id": {
            "$group": {"_id": {"_id": "$_id"}, "row": {"$first": "$$ROOT"}}
        },
    },
    "explode": {
        "legacy_name": {"$unwind": "$legacy_name"},
        "_id": {"$unwind": "$_id"},
    },
    "join left_on": {
        "legacy_name": {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "legacy_name",
                "foreignField": "_id",
                "as": "framesupplier",
            }
        },
        "_id": {
            "$lookup": {
                "from": "FrameSupplier",
                "localField": "_id",
                "foreignField": "_id",
                "as": "framesupplier",
            }
        },
    },
    "rename": {
        "legacy_name": {"$set": {"other": "$legacy_name"}},
        "_id": {"$set": {"other": "$_id"}},
    },
    "fill_null": {
        "legacy_name": {
            "$set": {"legacy_name": {"$ifNull": ["$legacy_name", 0]}}
        },
        "_id": {"$set": {"_id": {"$ifNull": ["$_id", 0]}}},
    },
    "describe": {
        "legacy_name": {
            "$group": {
                "_id": None,
                "c0_count": {
                    "$sum": {"$cond": [{"$gt": ["$legacy_name", None]}, 1, 0]}
                },
                "c0_nulls": {
                    "$sum": {"$cond": [{"$gt": ["$legacy_name", None]}, 0, 1]}
                },
                "c0_mean": {"$avg": "$legacy_name"},
                "c0_std": {"$stdDevSamp": "$legacy_name"},
                "c0_min": {"$min": "$legacy_name"},
                "c0_max": {"$max": "$legacy_name"},
            }
        },
        "_id": {
            "$group": {
                "_id": None,
                "c0_count": {
                    "$sum": {"$cond": [{"$gt": ["$_id", None]}, 1, 0]}
                },
                "c0_nulls": {
                    "$sum": {"$cond": [{"$gt": ["$_id", None]}, 0, 1]}
                },
                "c0_mean": {"$avg": "$_id"},
                "c0_std": {"$stdDevSamp": "$_id"},
                "c0_min": {"$min": "$_id"},
                "c0_max": {"$max": "$_id"},
            }
        },
    },
    "unpivot on": {
        "legacy_name": {
            "$set": {
                "_unpivot": [
                    {"variable": "legacy_name", "value": "$legacy_name"}
                ]
            }
        },
        "_id": {"$set": {"_unpivot": [{"variable": "_id", "value": "$_id"}]}},
    },
    "unpivot index": {
        "legacy_name": {
            "$set": {"_unpivot": [{"variable": "num", "value": "$num"}]}
        },
        "_id": {"$set": {"_unpivot": [{"variable": "num", "value": "$num"}]}},
    },
    "time_bucket": {
        "legacy_name": {
            "$group": {
                "_id": {
                    "bucket": {
                        "$dateTrunc": {
                            "date": "$legacy_name",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                },
                "count": {"$sum": 1},
            }
        },
        "_id": {
            "$group": {
                "_id": {
                    "bucket": {
                        "$dateTrunc": {
                            "date": "$_id",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                },
                "count": {"$sum": 1},
            }
        },
    },
    "bucket": {
        "legacy_name": {
            "$bucketAuto": {
                "groupBy": "$legacy_name",
                "buckets": 3,
                "output": {"count": {"$sum": 1}},
            }
        },
        "_id": {
            "$bucketAuto": {
                "groupBy": "$_id",
                "buckets": 3,
                "output": {"count": {"$sum": 1}},
            }
        },
    },
    "pivot index": {
        "legacy_name": {
            "$group": {
                "_id": {"legacy_name": "$legacy_name", "text": "$text"},
                "value": {"$sum": 1},
            }
        },
        "_id": {
            "$group": {
                "_id": {"_id": "$_id", "text": "$text"},
                "value": {"$sum": 1},
            }
        },
    },
    "pivot on": {
        "legacy_name": {
            "$group": {
                "_id": {"text": "$text", "legacy_name": "$legacy_name"},
                "value": {"$sum": 1},
            }
        },
        "_id": {
            "$group": {
                "_id": {"text": "$text", "_id": "$_id"},
                "value": {"$sum": 1},
            }
        },
    },
    "top": {
        "legacy_name": {
            "$group": {
                "_id": {"legacy_name": "$legacy_name"},
                "count": {"$sum": 1},
            }
        },
        "_id": {"$group": {"_id": {"_id": "$_id"}, "count": {"$sum": 1}}},
    },
    "filter key": {
        "legacy_name": {"$match": {"legacy_name": 1}},
        "_id": {"$match": {"_id": 1}},
    },
    "expression": {
        "legacy_name": {"$set": {"x": "$legacy_name"}},
        "_id": {"$set": {"x": "$_id"}},
    },
    "accumulator": {
        "legacy_name": {
            "$group": {"_id": {"text": "$text"}, "t": {"$sum": "$legacy_name"}}
        },
        "_id": {"$group": {"_id": {"text": "$text"}, "t": {"$sum": "$_id"}}},
    },
}


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("spare", SPARE)
def test_the_python_name_is_refused_in_every_step(database, verb, spare):
    with pytest.raises(QueryError) as caught:
        VERBS[verb](frame(), spare)
    error = caught.value
    assert f"{spare!r} is not a column of the result" in str(error)
    assert f"stored as {SPARE[spare]!r}" in str(error)
    assert error.beanie_hint
    assert SPARE[spare] in error.beanie_hint


@pytest.mark.parametrize("spare", SPARE)
def test_every_step_says_it_in_the_same_words(database, spare):
    texts = set()
    for call in VERBS.values():
        with pytest.raises(QueryError) as caught:
            call(frame(), spare)
        texts.add((str(caught.value), caught.value.beanie_hint))
    assert len(texts) == 1, texts


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("stored", ["legacy_name", "_id"])
def test_the_stored_name_is_accepted_in_every_step(database, verb, stored):
    stages = VERBS[verb](frame(), stored).get_aggregation_pipeline()
    assert stages[0] == FIRST_STAGE[verb][stored]


def test_the_field_of_the_model_is_understood(database):
    built = frame().select(FrameAll.renamed).sort(FrameAll.renamed)
    assert "legacy_name" in str(plan(built))
    frame().filter(FrameAll.renamed == "a")
    frame().group_by(FrameAll.renamed)


def test_a_name_that_matches_nothing_gets_the_closest_column(database):
    with pytest.raises(QueryError, match=r"did you mean 'legacy_name'"):
        frame().group_by("legacy_nam")


def test_the_spare_name_is_not_offered_as_the_closest_column(database):
    with pytest.raises(QueryError) as caught:
        frame().group_by("renamd")
    assert "did you mean 'renamed'" not in str(caught.value)


def test_a_column_that_an_earlier_step_made_hides_the_spare_name(database):
    # `renamed` is a column of this result, the step made it
    assert (
        frame().with_columns(renamed=agg.Col("text")).sort("renamed")
    ).get_aggregation_pipeline() == [
        {"$set": {"renamed": "$text"}},
        {"$sort": {"renamed": 1}},
    ]
    assert (
        frame().rename(legacy_name="renamed").sort("renamed")
    ).get_aggregation_pipeline() == [
        {"$set": {"renamed": "$legacy_name"}},
        {"$unset": ["legacy_name"]},
        {"$sort": {"renamed": 1}},
    ]
    assert (
        frame().select(renamed=FrameAll.text).sort("renamed")
    ).get_aggregation_pipeline() == [
        {"$project": {"renamed": "$text"}},
        {"$sort": {"renamed": 1}},
    ]
    assert (
        frame().group_by(renamed="text").agg(n=agg.Count()).sort("renamed")
    ).get_aggregation_pipeline() == [
        {"$group": {"_id": {"renamed": "$text"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "renamed": "$_id.renamed", "n": "$n"}},
        {"$sort": {"renamed": 1}},
    ]


def test_after_a_select_the_spare_name_is_unknown_not_spare(database):
    built = frame().select("legacy_name")
    with pytest.raises(QueryError, match="not a field of the model"):
        built.sort("renamed")


def test_a_revision_field_that_the_model_does_not_keep_says_so(database):
    """With `use_revision` off the field `beanie_revision_id` is not stored.
    The message must not send the user to a stored name that is refused too."""
    with pytest.raises(QueryError) as caught:
        frame().sort("beanie_revision_id")
    text = str(caught.value)
    assert "use_revision" in text
    assert "stored as" not in text
    assert "use_revision" in caught.value.beanie_hint
    assert "Model._revision" not in caught.value.beanie_hint


def test_the_filter_of_a_find_query_is_read_as_a_frame_filter(database):
    """`find({...}).frame()` hands its filter to the Frame, and the Frame
    reads the keys as it does in `filter({...})`: an unknown name was refused
    there before, and now the Python name of an aliased field is too. A find
    query that is not turned into a Frame does not check its dict keys."""
    for key in ("zzz", "renamed", "id"):
        with pytest.raises(QueryError):
            FrameAll.find({key: 1}).frame()
        FrameAll.find({key: 1})  # the query itself is not checked
    FrameAll.find({"legacy_name": 1}).frame()
    FrameAll.find({"_id": 1}).frame()


def test_a_model_with_revisions_does_not_say_it_keeps_none(database):
    """With `use_revision` ON the revision is kept and its stored name is
    `_revision_id`: the Python name gets the ordinary message with the stored
    name, not the one of a model without revisions."""
    built = Revised.find().frame()
    built.select("_revision_id")
    with pytest.raises(QueryError) as caught:
        built.select("beanie_revision_id")
    text = str(caught.value)
    assert "use_revision" not in text
    assert "stored as '_revision_id'" in text
    assert "use_revision" not in (caught.value.beanie_hint or "")
