"""The code reader reads code that names a model class: `Product.find(...)`,
`.frame()`, `Frame(Product)`. Each case states the code once as text and once
as the real calls, and compares the pipelines (docs/batteries/admin-data.md
"Code instead of a pipeline"; docs/batteries/mcp.md "What the client gets").
The code reader by collection name is in test_code_reads.py. An MCP tool call
that reads code about a model belongs to the MCP area."""

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import CodeError, QueryError
from beanie.fields import Link, PydanticObjectId
from beanie.operators import In, Or
from beanie.platform.explore._code import read_code
from tests.support.database import init

pytestmark = pytest.mark.feature


class Supplier(Document):
    name: str


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: PydanticObjectId | None = None


class Buyer(BaseModel):
    country: str
    tier: str


class OrderLine(BaseModel):
    sku: str
    quantity: int
    price: float


class Order(Document):
    buyer: Buyer
    lines: list[OrderLine]


class Author(Document):
    name: str


class Book(Document):
    title: str
    author: Link[Author] | None = None


MODELS = {
    "Product": Product,
    "Supplier": Supplier,
    "Order": Order,
    "Author": Author,
    "Book": Book,
}


@pytest.fixture
async def database():
    async with init(Supplier, Product, Order, Author, Book) as database:
        yield database


def read(source):
    return read_code(source, models=MODELS)


CASES = [
    (
        'Product.find(Product.price > 5).frame().sort("-price")',
        lambda: Product.find(Product.price > 5).frame().sort("-price"),
    ),
    (
        "Product.find().frame().filter(Product.price >= 5)"
        '.filter(Product.category == "books")',
        lambda: (
            Product.find()
            .frame()
            .filter(Product.price >= 5)
            .filter(Product.category == "books")
        ),
    ),
    (
        "Product.find().frame().group_by(Product.category)"
        ".agg(products=agg.Count(), best=agg.Max(Product.price))",
        lambda: (
            Product.find()
            .frame()
            .group_by(Product.category)
            .agg(products=agg.Count(), best=agg.Max(Product.price))
        ),
    ),
    (
        "Order.find().frame().group_by(Order.buyer.country)"
        ".agg(orders=agg.Count()).sort('-orders').limit(3)",
        lambda: (
            Order.find()
            .frame()
            .group_by(Order.buyer.country)
            .agg(orders=agg.Count())
            .sort("-orders")
            .limit(3)
        ),
    ),
    (
        "Product.find().frame().join(Supplier, "
        'left_on=Product.supplier_id, how="left")',
        lambda: (
            Product.find()
            .frame()
            .join(Supplier, left_on=Product.supplier_id, how="left")
        ),
    ),
    (
        "Product.find().frame().with_columns(doubled=Product.price * 2)",
        lambda: Product.find().frame().with_columns(doubled=Product.price * 2),
    ),
    (
        "Order.find().frame().filter(agg.Size(Order.lines) > 1)",
        lambda: Order.find().frame().filter(agg.Size(Order.lines) > 1),
    ),
    (
        'Product.find(In(Product.category, ["books", "toys"])).frame()',
        lambda: Product.find(In(Product.category, ["books", "toys"])).frame(),
    ),
    (
        "Product.find(Or(Product.price < 2, "
        'Product.category == "toys")).frame()',
        lambda: Product.find(
            Or(Product.price < 2, Product.category == "toys")
        ).frame(),
    ),
    (
        "Product.find().frame().facet("
        'total=lambda branch: branch.count("products"), '
        'top=lambda branch: branch.sort("-price").limit(1))',
        lambda: (
            Product.find()
            .frame()
            .facet(
                total=lambda branch: branch.count("products"),
                top=lambda branch: branch.sort("-price").limit(1),
            )
        ),
    ),
    (
        "Product.find().frame().top(Product.category, n=2)",
        lambda: Product.find().frame().top(Product.category, n=2),
    ),
    (
        "Product.find().frame().sample(3)",
        lambda: Product.find().frame().sample(3),
    ),
    (
        "Product.find().frame().with_columns("
        "share=Product.price / agg.Sum(Product.price).over(window='all'))",
        lambda: (
            Product.find()
            .frame()
            .with_columns(
                share=Product.price / agg.Sum(Product.price).over(window="all")
            )
        ),
    ),
    (
        "Product.find().frame().filter("
        "Product.price > agg.Avg(Product.price).over(window='all'))",
        lambda: (
            Product.find()
            .frame()
            .filter(Product.price > agg.Avg(Product.price).over(window="all"))
        ),
    ),
]


@pytest.mark.parametrize(
    "source, real", CASES, ids=[case[0][:50] for case in CASES]
)
@pytest.mark.usefixtures("database")
def test_the_reader_gives_the_pipeline_the_real_code_gives(source, real):
    query = read(source)
    assert query.pipeline == real().get_aggregation_pipeline()
    assert (
        query.collection == real().document_model.beanie_model.collection_name
    )


@pytest.mark.usefixtures("database")
def test_a_find_alone_is_a_match():
    query = read('Product.find(Product.category == "books")')
    assert query.collection == "Product"
    assert query.pipeline == [{"$match": {"category": "books"}}]


@pytest.mark.usefixtures("database")
def test_a_find_without_criteria_is_the_whole_collection():
    assert read("Product.find()").pipeline == []


@pytest.mark.usefixtures("database")
def test_the_frame_class_may_be_called_with_a_model():
    query = read("Frame(Product).limit(2)")
    assert query.pipeline == [{"$limit": 2}]
    assert query.collection == "Product"


@pytest.mark.usefixtures("database")
def test_a_union_of_two_models_reads():
    query = read("Product.find().frame().union(Supplier)")
    assert query.pipeline == [{"$unionWith": "Supplier"}]
    assert query.reads == ("Product", "Supplier")


@pytest.mark.usefixtures("database")
def test_a_find_alone_keeps_the_links_of_the_model():
    # fetch_links is not a keyword of find in the reader: the Frame made from
    # the find always opens the links
    query = read("Book.find()")
    real = Book.find().frame()
    assert query.pipeline == real.get_aggregation_pipeline()
    assert any("$lookup" in stage for stage in query.pipeline)


@pytest.mark.usefixtures("database")
def test_a_model_that_is_not_known_is_refused_with_the_known_ones():
    with pytest.raises(QueryError, match="Ghost") as caught:
        read("Ghost.find().frame()")
    assert "Product" in (caught.value.beanie_hint or "")


@pytest.mark.usefixtures("database")
def test_a_field_that_does_not_exist_is_refused():
    with pytest.raises(QueryError, match="nope"):
        read("Product.find(Product.nope > 1).frame()")


@pytest.mark.usefixtures("database")
def test_the_result_must_be_a_query_not_a_value():
    with pytest.raises(QueryError, match="query"):
        read("Product.price")
    with pytest.raises(QueryError, match="query"):
        read("42")


@pytest.mark.parametrize(
    "source, words",
    [
        ("Product()", "calling Product"),
        ("Product.nosuch", "the field 'nosuch' of Product"),
    ],
)
@pytest.mark.usefixtures("database")
def test_a_model_refusal_says_what_was_wrong(source, words):
    with pytest.raises(CodeError, match=words):
        read(source)
