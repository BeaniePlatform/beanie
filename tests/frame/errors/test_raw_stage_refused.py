"""`raw_stage()` refuses a stage that writes data (`$out`, `$merge`) and any
JavaScript (`$function`, `$accumulator`, `$where`), at any depth, with
`QueryError` and a hint that names `aggregate()` (docs/frame/reference.md
"Raw stages")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class FrameProduct(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(FrameProduct) as database:
        yield database


def frame():
    return FrameProduct.find().frame()


WRITE_HINT = "use aggregate() for it"


REFUSED = [
    ({"$out": "copy"}, "$out writes data and is not allowed in raw_stage"),
    (
        {"$out": {"db": "other", "coll": "copy"}},
        "$out writes data and is not allowed in raw_stage",
    ),
    (
        {"$merge": {"into": "copy"}},
        "$merge writes data and is not allowed in raw_stage",
    ),
    (
        {"$unionWith": {"coll": "x", "pipeline": [{"$out": "copy"}]}},
        "$out writes data and is not allowed in raw_stage",
    ),
    (
        {
            "$lookup": {
                "from": "x",
                "as": "y",
                "pipeline": [{"$merge": {"into": "copy"}}],
            }
        },
        "$merge writes data and is not allowed in raw_stage",
    ),
    (
        {"$facet": {"a": [{"$out": "copy"}]}},
        "$out writes data and is not allowed in raw_stage",
    ),
    (
        {
            "$addFields": {
                "x": {"$function": {"body": "f", "args": [], "lang": "js"}}
            }
        },
        "$function runs JavaScript on the server and is not allowed in raw_stage",
    ),
    (
        {
            "$match": {
                "$expr": {"$function": {"body": "f", "args": [], "lang": "js"}}
            }
        },
        "$function runs JavaScript on the server and is not allowed in raw_stage",
    ),
    (
        {"$group": {"_id": None, "x": {"$accumulator": {"init": "f"}}}},
        "$accumulator runs JavaScript on the server and is not allowed in raw_stage",
    ),
    (
        {"$match": {"$where": "this.total > 1"}},
        "$where runs JavaScript on the server and is not allowed in raw_stage",
    ),
    (
        {"$match": {"$and": [{"a": 1}, {"$where": "true"}]}},
        "$where runs JavaScript on the server and is not allowed in raw_stage",
    ),
]


@pytest.mark.parametrize(
    "stage, words", REFUSED, ids=[str(i) for i in range(len(REFUSED))]
)
def test_raw_stage_refuses_writes_and_javascript(database, stage, words):
    with pytest.raises(QueryError) as caught:
        frame().raw_stage(stage)
    assert words in str(caught.value)
    assert "aggregate()" in str(caught.value) or "driver" in str(caught.value)


def test_the_hint_of_a_write_stage_names_aggregate(database):
    with pytest.raises(QueryError) as caught:
        frame().raw_stage({"$out": "copy"})
    assert WRITE_HINT in str(caught.value)


def test_a_refused_stage_leaves_the_frame_as_it_was(database):
    base = frame().filter(FrameProduct.price > 1)
    with pytest.raises(QueryError):
        base.raw_stage({"$out": "copy"})
    assert base.get_aggregation_pipeline() == [
        {"$match": {"price": {"$gt": 1}}}
    ]


@pytest.mark.parametrize(
    "stage",
    [
        {"$sample": {"size": 2}},
        {"$match": {"category": "paid"}},
        {"$addFields": {"x": "$out"}},
        {"$addFields": {"out": 1, "merge": 2}},
        {
            "$lookup": {
                "from": "products",
                "as": "p",
                "pipeline": [{"$match": {"price": {"$gt": 1}}}],
            }
        },
        {"$unionWith": {"coll": "orders", "pipeline": []}},
    ],
)
def test_the_other_raw_stages_pass_as_before(database, stage):
    built = frame().raw_stage(stage)
    assert built.get_aggregation_pipeline()[-1] == stage
