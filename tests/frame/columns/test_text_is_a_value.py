"""One rule for the keyword values of `select()`, `with_columns()` and
`fill_null()` (docs/frame/columns.md "Text is a value", docs/frame/errors.md "A
text that is a name"): a model field, an agg expression or `agg.Col` is a
reference, anything else is a value. A text that names a field is refused with
a hint instead of being stored as a silent text."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Supplier(Document):
    name: str


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: PydanticObjectId | None = None


@pytest.fixture
async def database():
    async with init(Supplier, Product) as database:
        yield database


VERBS = ["select", "with_columns", "fill_null"]


def frame():
    return Product.find().frame()


def stage(builder):
    return builder.get_aggregation_pipeline()[-1]


def key(verb):
    """The name of the column: fill_null needs a field that exists."""
    return "category" if verb == "fill_null" else "x"


def build(verb, source=None, **kwargs):
    kwargs = {key(verb): value for value in kwargs.values()}
    return getattr(source or frame(), verb)(**kwargs)


def value_of(verb, built):
    spec = stage(built)
    if verb == "select":
        return spec["$project"]["x"]
    if verb == "with_columns":
        return spec["$set"]["x"]
    return spec["$set"]["category"]["$ifNull"][1]


@pytest.mark.parametrize("verb", VERBS)
def test_plain_text_is_a_value(database, verb):
    assert value_of(verb, build(verb, x="new")) == "new"


@pytest.mark.parametrize("verb", VERBS)
def test_text_with_a_dollar_is_a_value(database, verb):
    assert value_of(verb, build(verb, x="$new")) == {"$literal": "$new"}


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("text", ["price", "name", "supplier_id"])
def test_text_that_names_a_field_is_refused(database, verb, text):
    with pytest.raises(QueryError, match=r"agg\.Col.*agg\.Lit"):
        build(verb, x=text)


@pytest.mark.parametrize("verb", VERBS)
def test_a_dotted_path_of_a_field_is_refused(database, verb):
    with pytest.raises(QueryError, match=r"agg\.Col"):
        build(verb, x="supplier_id.name")


@pytest.mark.parametrize("verb", VERBS)
def test_lit_writes_the_text_of_a_field_name(database, verb):
    assert value_of(verb, build(verb, x=agg.Lit("price"))) == {
        "$literal": "price"
    }


@pytest.mark.parametrize("verb", VERBS)
def test_col_reads_a_path(database, verb):
    # a path the model does not list, so the names are switched off first
    source = frame().raw_stage({"$match": {}})
    assert value_of(
        verb, build(verb, source=source, x=agg.Col("supplier.name"))
    ) == ("$supplier.name")


@pytest.mark.parametrize("verb", VERBS)
def test_a_model_field_is_a_reference(database, verb):
    assert value_of(verb, build(verb, x=Product.price)) == "$price"


@pytest.mark.parametrize("verb", ["select", "with_columns"])
def test_numbers_and_bools_are_values(database, verb):
    for value in (0, 1, 2.5, True, False):
        got = value_of(verb, build(verb, x=value))
        assert got in (value, {"$literal": value})
        if verb == "select":
            assert got == {"$literal": value}


def test_select_positional_text_is_still_a_field(database):
    assert stage(frame().select("name", "price")) == {
        "$project": {"name": 1, "price": 1}
    }


def test_text_that_names_a_joined_field_is_refused(database):
    joined = frame().join(Supplier, left_on=Product.supplier_id)
    for verb in VERBS:
        with pytest.raises(QueryError, match=r"agg\.Col"):
            build(verb, joined, x="supplier.name")


def test_text_that_names_a_column_of_an_earlier_step_is_refused(database):
    made = frame().with_columns(total=Product.price * 2)
    with pytest.raises(QueryError, match=r"agg\.Col"):
        made.select(x="total")
