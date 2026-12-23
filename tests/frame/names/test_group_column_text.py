"""A text that names a column of a group (made by `group_by().agg()`) is an
error in the steps after it, like a text that names a joined column: a plain
text is a value, so `agg.Col` or `agg.Lit` says what was meant
(docs/frame/errors.md "Group keys")."""

import pytest

from beanie import Document, agg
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


def grouped():
    return frame().group_by(kind="category").agg(revenue=agg.Sum("price"))


GROUP_HINT = "is a column of the group, and a plain text is a value here"


@pytest.mark.parametrize(
    "step",
    [
        lambda f: f.with_columns(label="revenue"),
        lambda f: f.with_columns(label="kind"),
        lambda f: f.select(label="revenue"),
        lambda f: f.fill_null(revenue="revenue"),
    ],
    ids=["with_columns agg", "with_columns key", "select", "fill_null"],
)
def test_a_text_that_names_a_column_of_a_group_is_refused(database, step):
    with pytest.raises(QueryError) as caught:
        step(grouped())
    assert GROUP_HINT in str(caught.value)
    assert "agg.Col(" in str(caught.value)
    assert "agg.Lit(" in str(caught.value)


def test_a_key_given_by_keyword_is_a_column_of_the_group(database):
    built = frame().group_by(kind="category").agg(n=agg.Count())
    with pytest.raises(QueryError, match="'kind' is a column of the group"):
        built.with_columns(label="kind")


def test_col_and_lit_still_say_what_was_meant(database):
    built = grouped().with_columns(
        label=agg.Col("revenue"), name=agg.Lit("revenue")
    )
    stages = built.get_aggregation_pipeline()
    assert stages[-1]["$set"]["label"] == "$revenue"
    assert stages[-1]["$set"]["name"] == {"$literal": "revenue"}


def test_a_text_that_is_not_a_column_is_a_value(database):
    built = grouped().with_columns(label="plain text")
    assert built.get_aggregation_pipeline()[-1] == {
        "$set": {"label": "plain text"}
    }
