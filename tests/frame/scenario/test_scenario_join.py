"""docs/frame/join.md: the examples of the page with the rows the page prints:
join (how, the name of the new field, lifting the fields to the top), lookup,
explode and links."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import Link, PydanticObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Supplier(Document):
    name: str
    country: str


class Product(Document):
    name: str
    supplier_id: PydanticObjectId | None = None
    tags: list[str] = []


class Shipment(Document):
    supplier: str
    supplier_id: PydanticObjectId


class Buyer(Document):
    name: str


class Parcel(Document):
    total: float
    customer: Link[Buyer]


@pytest.fixture
async def database():
    async with init(Supplier, Product, Shipment, Buyer, Parcel) as database:
        yield database


@pytest.fixture
async def shelf(database):
    acme = await Supplier(name="Acme", country="CR").insert()
    beta = await Supplier(name="Beta", country="DE").insert()
    await Product(name="Steak", supplier_id=acme.id).insert()
    await Product(name="Milka", supplier_id=beta.id).insert()
    await Product(name="Ham").insert()
    await Product(
        name="Tony's", supplier_id=beta.id, tags=["sweet", "dark"]
    ).insert()
    return {"Acme": acme, "Beta": beta}


@pytest.mark.usefixtures("shelf")
async def test_a_left_join_keeps_a_product_without_a_supplier():
    """docs/frame/join.md "join"."""
    rows = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, as_="sup", how="left")
        .sort("name")
        .select("name", "sup.name")
        .to_list()
    )
    by_name = {row["name"]: row for row in rows}
    assert list(by_name) == ["Ham", "Milka", "Steak", "Tony's"]
    assert "sup" not in by_name["Ham"]
    assert by_name["Milka"]["sup"] == {"name": "Beta"}
    assert by_name["Steak"]["sup"] == {"name": "Acme"}


@pytest.mark.usefixtures("shelf")
async def test_without_as_the_new_field_has_the_class_name_in_lower_case():
    """docs/frame/join.md "join"."""
    rows = await (
        Product.find()
        .frame()
        .filter(Product.name == "Steak")
        .join(Supplier, left_on=Product.supplier_id)
        .select("name", "supplier.name")
        .to_list()
    )
    assert [row["supplier"] for row in rows] == [{"name": "Acme"}]


@pytest.mark.usefixtures("shelf")
def test_a_name_that_is_a_column_is_refused_for_the_new_field():
    """docs/frame/join.md "join"."""
    with pytest.raises(QueryError) as caught:
        Shipment.find().frame().join(Supplier, left_on="supplier_id")
    assert str(caught.value) == (
        "as_='supplier' would replace the column 'supplier'; "
        "give the joined documents another name with as_"
    )


@pytest.mark.usefixtures("shelf")
@pytest.mark.parametrize("how", ["right", "outer"])
def test_any_other_value_of_how_raises(how):
    """docs/frame/join.md "join"."""
    with pytest.raises(QueryError, match="how must be 'inner' or 'left'"):
        Product.find().frame().join(Supplier, left_on="supplier_id", how=how)


@pytest.mark.usefixtures("shelf")
async def test_an_inner_join_leaves_out_the_product_without_a_supplier():
    """docs/frame/join.md "join"."""
    rows = await (
        Product.find()
        .frame()
        .join(Supplier, left_on="supplier_id", how="inner")
        .select("name")
        .sort("name")
        .to_list()
    )
    assert [row["name"] for row in rows] == ["Milka", "Steak", "Tony's"]


@pytest.mark.usefixtures("shelf")
async def test_the_joined_fields_can_be_used_in_later_steps():
    """docs/frame/join.md "join"."""
    rows = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, how="inner")
        .filter({"supplier.country": "CR"})
        .select("name", "supplier.name")
        .to_list()
    )
    assert [(row["name"], row["supplier"]) for row in rows] == [
        ("Steak", {"name": "Acme"})
    ]


@pytest.mark.usefixtures("shelf")
async def test_the_joined_fields_are_lifted_to_the_top_with_col():
    """docs/frame/join.md "Lift the joined fields to the top"."""
    rows = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, how="inner")
        .select("name", supplier_name=agg.Col("supplier.name"))
        .sort("name")
        .to_list()
    )
    assert [(row["name"], row["supplier_name"]) for row in rows] == [
        ("Milka", "Beta"),
        ("Steak", "Acme"),
        ("Tony's", "Beta"),
    ]
    assert "supplier" not in rows[0]
    kept = await (
        Product.find()
        .frame()
        .join(Supplier, left_on=Product.supplier_id, how="inner")
        .with_columns(supplier_name=agg.Col("supplier.name"))
        .filter(Product.name == "Steak")
        .to_list()
    )
    assert kept[0]["supplier_name"] == "Acme"
    assert kept[0]["supplier"]["country"] == "CR"


@pytest.mark.usefixtures("shelf")
async def test_lookup_keeps_the_matches_as_a_list():
    """docs/frame/join.md "lookup"."""
    rows = await (
        Product.find()
        .frame()
        .filter(Product.name == "Steak")
        .lookup(Supplier, left_on=Product.supplier_id)
        .select("name", "supplier")
        .to_list()
    )
    assert len(rows) == 1
    assert rows[0]["name"] == "Steak"
    assert [(s["name"], s["country"]) for s in rows[0]["supplier"]] == [
        ("Acme", "CR")
    ]
    assert set(rows[0]["supplier"][0]) == {"_id", "name", "country"}


@pytest.mark.usefixtures("shelf")
async def test_explode_gives_a_row_for_each_element_and_drops_an_empty_list():
    """docs/frame/join.md "explode"."""
    rows = await (
        Product.find()
        .frame()
        .explode(Product.tags)
        .select("name", "tags")
        .to_list()
    )
    assert [(row["name"], row["tags"]) for row in rows] == [
        ("Tony's", "sweet"),
        ("Tony's", "dark"),
    ]


@pytest.mark.usefixtures("shelf")
async def test_the_elements_of_a_list_field_are_counted_over_all_documents():
    """docs/frame/join.md "explode"."""
    await Product(name="Bar", tags=["dark"]).insert()
    rows = await (
        Product.find()
        .frame()
        .explode(Product.tags)
        .group_by(Product.tags)
        .agg(n=agg.Count())
        .sort("tags")
        .to_list()
    )
    assert rows == [{"tags": "dark", "n": 2}, {"tags": "sweet", "n": 1}]


@pytest.mark.usefixtures("database")
async def test_a_model_with_a_link_needs_no_join():
    """docs/frame/join.md "Links"."""
    ann = await Buyer(name="Ann").insert()
    await Parcel(total=5.0, customer=ann).insert()
    rows = await Frame(Parcel).select("total", "customer.name").to_list()
    assert len(rows) == 1
    assert rows[0]["total"] == 5.0
    assert rows[0]["customer"] == {"name": "Ann"}


@pytest.mark.usefixtures("database")
def test_a_typo_below_a_link_has_a_hint_in_the_attribute_form_only():
    """docs/frame/join.md "Links"."""
    with pytest.raises(QueryError, match="did you mean 'name'"):
        Frame(Parcel).select(Parcel.customer.nmae)
    unchecked = Frame(Parcel).select("customer.nmae")
    assert unchecked.get_aggregation_pipeline() == [
        {
            "$lookup": {
                "from": "Buyer",
                "localField": "customer.$id",
                "foreignField": "_id",
                "as": "_link_customer",
            }
        },
        {
            "$unwind": {
                "path": "$_link_customer",
                "preserveNullAndEmptyArrays": True,
            }
        },
        {
            "$addFields": {
                "customer": {
                    "$cond": {
                        "if": {"$ifNull": ["$_link_customer", False]},
                        "then": "$_link_customer",
                        "else": "$customer",
                    }
                }
            }
        },
        {"$project": {"_link_customer": 0}},
        {"$project": {"customer.nmae": 1}},
    ]


@pytest.mark.usefixtures("database")
async def test_a_link_is_not_opened_for_a_count_or_a_group_by_the_link():
    """docs/frame/join.md "Links"."""
    ann = await Buyer(name="Ann").insert()
    await Parcel(total=5.0, customer=ann).insert()
    await Parcel(total=7.0, customer=ann).insert()
    assert await Frame(Parcel).count().value() == 2
    rows = await (
        Frame(Parcel).group_by(Parcel.customer).agg(n=agg.Count()).to_list()
    )
    assert len(rows) == 1
    assert rows[0]["n"] == 2
    assert rows[0]["customer"].id == ann.id


@pytest.mark.usefixtures("database")
async def test_without_links_the_link_stays_as_it_is_stored():
    """docs/frame/join.md "Links"."""
    ann = await Buyer(name="Ann").insert()
    await Parcel(total=5.0, customer=ann).insert()
    rows = (
        await Frame(Parcel, links=False).select("total", "customer").to_list()
    )
    assert rows[0]["customer"].id == ann.id
