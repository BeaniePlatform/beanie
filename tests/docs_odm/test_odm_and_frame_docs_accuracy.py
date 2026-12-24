"""Runnable code and prose checks for ODM and Frame docs accuracy (BT-33):
BEANI-1246, BEANI-1247, BEANI-1249, BEANI-1588, BEANI-1589, BEANI-1590,
BEANI-1591, BEANI-1592, BEANI-1593, BEANI-1852."""

import re

import pytest

from beanie import Document, agg
from beanie.exceptions import OperatorValueError, QueryError
from beanie.fields import Link, Sensitive
from beanie.operators import Or, Text
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
FRAME_COLUMNS = DOCS / "frame" / "columns.md"
FRAME_REFERENCE = DOCS / "frame" / "reference.md"
FRAME_SENSITIVE = DOCS / "frame" / "sensitive.md"
ODM_QUICKSTART = DOCS / "odm" / "quickstart.md"
ODM_NATIVE_CORE = DOCS / "odm" / "native-core.md"
ODM_FIND = DOCS / "odm" / "find.md"
ODM_SOFT_DELETE = DOCS / "odm" / "soft-delete.md"
ODM_INHERITANCE = DOCS / "odm" / "inheritance.md"
ODM_SENSITIVE = DOCS / "odm" / "sensitive.md"
ODM_MULTI_DB = DOCS / "odm" / "multiple-databases.md"
ODM_INIT = DOCS / "odm" / "init.md"
NOTEBOOK_SECURITY = DOCS / "batteries" / "admin-notebook-security.md"
ROLES_PAGE = DOCS / "batteries" / "roles.md"


class CatalogItem(Document):
    name: str
    price: float
    qty: int = 1

    class Settings:
        name = "doc_audit_catalog_items"


class Article(Document):
    slug: str
    body: str

    class Settings:
        name = "doc_audit_articles"


class SoftTag(Document):
    label: str

    class Settings:
        name = "doc_audit_soft_tags"
        use_soft_delete = True


class SoftCard(Document):
    title: str
    tag: Link[SoftTag] | None = None

    class Settings:
        name = "doc_audit_soft_cards"
        use_soft_delete = True


class FleetVehicle(Document):
    color: str

    class Settings:
        name = "doc_audit_fleet"
        is_root = True


class FleetCar(FleetVehicle):
    body: str


class VaultCustomer(Document):
    name: str
    email: Sensitive[str]

    class Settings:
        name = "doc_audit_vault_customers"


# ---------------------------------------------------------------------------
# BEANI-1246 & BEANI-1247: docs/frame/columns.md and docs/frame/reference.md
# ---------------------------------------------------------------------------


async def test_frame_columns_concat_and_upper_examples_run():
    async with init(CatalogItem):
        await CatalogItem(name="apple", price=5.0, qty=3).insert()

        concat_rows = await (
            CatalogItem.find()
            .frame()
            .with_columns(tagged=agg.Concat(CatalogItem.name, "x"))
            .select("tagged")
            .to_list()
        )
        assert [row["tagged"] for row in concat_rows] == ["applex"]

        upper_rows = await (
            CatalogItem.find()
            .frame()
            .with_columns(shout=agg.Upper(CatalogItem.name))
            .select("shout")
            .to_list()
        )
        assert [row["shout"] for row in upper_rows] == ["APPLE"]

        op_rows = await (
            CatalogItem.find()
            .frame()
            .with_columns(shout=agg.Op("$toUpper", CatalogItem.name))
            .select("shout")
            .to_list()
        )
        assert [row["shout"] for row in op_rows] == ["APPLE"]

        with pytest.raises(OperatorValueError) as caught:
            CatalogItem.find().frame().with_columns(
                shout={"$toUpper": "$name"}
            )
        assert "$toUpper" in str(caught.value)
        assert caught.value.beanie_hint


def test_frame_columns_doc_replaces_broken_concat_and_raw_dict_examples():
    columns_text = FRAME_COLUMNS.read_text(encoding="utf-8")
    assert 'Product.name + "x"' not in columns_text
    assert 'agg.Concat(Product.name, "x")' in columns_text
    assert 'with_columns(shout={"$toUpper": "$name"})' not in columns_text
    assert "write the MongoDB expression as a dictionary" not in columns_text
    assert "agg.Upper(Product.name)" in columns_text
    assert 'agg.Op("$toUpper", Product.name)' in columns_text

    reference_text = FRAME_REFERENCE.read_text(encoding="utf-8")
    with_columns_row = next(
        line
        for line in reference_text.splitlines()
        if line.startswith("| `with_columns(**fields)`")
    )
    assert "agg" in with_columns_row


# ---------------------------------------------------------------------------
# BEANI-1249: docs/odm/quickstart.md vs docs/odm/native-core.md
# ---------------------------------------------------------------------------


def test_quickstart_install_command_matches_native_core():
    quickstart = ODM_QUICKSTART.read_text(encoding="utf-8")
    native_core = ODM_NATIVE_CORE.read_text(encoding="utf-8")
    assert 'pip install --pre "beanie>=3.0.0b1"' in native_core
    assert 'pip install --pre "beanie>=3.0.0b1"' in quickstart
    assert "beanie-core" in quickstart
    assert "native-core.md" in quickstart


# ---------------------------------------------------------------------------
# BEANI-1588: Text inside Or raises QueryError in both find() and fetch_links
# ---------------------------------------------------------------------------


async def test_text_inside_or_raises_query_error_with_and_without_fetch_links():
    async with init(Article):
        for fetch_links in (False, True):
            query = Article.find(
                Or(Text("cat"), Article.slug == "b"),
                fetch_links=fetch_links,
            )
            with pytest.raises(QueryError) as caught:
                await query.to_list()
            assert "$text" in str(caught.value)
            assert caught.value.beanie_hint


# ---------------------------------------------------------------------------
# BEANI-1589: docs/odm/soft-delete.md consistency on with_deleted + links
# ---------------------------------------------------------------------------


async def test_soft_delete_with_deleted_and_fetch_links_loads_deleted_links():
    async with init(SoftTag, SoftCard):
        tag = await SoftTag(label="urgent").insert()
        card = await SoftCard(title="task", tag=tag).insert()
        await tag.delete()

        without_deleted = await SoftCard.get(card.id, fetch_links=True)
        assert without_deleted is not None
        assert isinstance(without_deleted.tag, Link)

        with_deleted = await SoftCard.get(
            card.id, fetch_links=True, with_deleted=True
        )
        assert with_deleted is not None
        assert isinstance(with_deleted.tag, SoftTag)
        assert with_deleted.tag.is_deleted() is True


def test_soft_delete_doc_has_no_contradiction_about_links():
    text = ODM_SOFT_DELETE.read_text(encoding="utf-8")
    assert (
        "`with_deleted` only decides about the document that is read, "
        "never about its links" not in text
    )
    assert "with_deleted=True" in text
    assert "fetch_links=True" in text


# ---------------------------------------------------------------------------
# BEANI-1590: docs/odm/inheritance.md row without _class_id in find() vs get()
# ---------------------------------------------------------------------------


async def test_inheritance_row_without_class_id_in_find_and_get():
    async with init(FleetVehicle, FleetCar) as db:
        inserted = await db.database["doc_audit_fleet"].insert_one(
            {"color": "legacy"}
        )
        raw_id = inserted.inserted_id

        root_found = await FleetVehicle.find().to_list()
        assert [type(v) for v in root_found] == [FleetVehicle]
        assert root_found[0].color == "legacy"

        with_children = await FleetVehicle.find(with_children=True).to_list()
        assert [type(v) for v in with_children] == [FleetVehicle]

        got_root = await FleetVehicle.get(raw_id)
        assert type(got_root) is FleetVehicle
        assert got_root.color == "legacy"

        assert await FleetCar.find().to_list() == []
        assert await FleetCar.get(raw_id) is None


def test_inheritance_doc_clarifies_rows_without_class_id():
    text = ODM_INHERITANCE.read_text(encoding="utf-8")
    section = text[text.index("## A row whose class is gone") :]
    assert "root-class" in section or "root class" in section
    assert "child-class" in section or "child class" in section
    assert "get()" in section


# ---------------------------------------------------------------------------
# BEANI-1591 & BEANI-1852: docs/odm/sensitive.md driver errors & hiding table
# ---------------------------------------------------------------------------


async def test_sensitive_hiding_object_vs_aggregate_and_frame():
    async with init(VaultCustomer):
        await VaultCustomer(name="Ann", email="ann@example.com").insert()

        customer = await VaultCustomer.find_one(VaultCustomer.name == "Ann")
        assert customer is not None
        assert "ann@example.com" not in str(customer.email)
        assert "ann@example.com" not in repr(customer.email)
        assert "ann@example.com" not in customer.model_dump_json()
        assert customer.email.reveal() == "ann@example.com"

        agg_rows = await VaultCustomer.aggregate(
            [{"$project": {"name": 1, "email": 1, "_id": 0}}]
        ).to_list()
        assert agg_rows == [{"name": "Ann", "email": "ann@example.com"}]

        frame_rows = await (
            VaultCustomer.find().frame().select("name", "email").to_list()
        )
        assert frame_rows[0]["email"] == "ann@example.com"


def test_sensitive_doc_lists_driver_errors_and_where_hiding_applies():
    text = ODM_SENSITIVE.read_text(encoding="utf-8")

    not_protect = text[text.index("## What it does not protect") :]
    not_protect = not_protect[: not_protect.index("\n## ", 1)]
    assert "DuplicateKeyError" in not_protect
    assert "BulkWriteError" in not_protect

    assert "## Where Beanie hides sensitive data and where it does not" in text
    table_section = text[
        text.index(
            "## Where Beanie hides sensitive data and where it does not"
        ) :
    ]
    table_section = table_section[: table_section.index("\n## ", 1)]
    for topic in (
        "model_dump",
        "model_dump_json",
        "aggregate",
        "Frame",
        "notebook",
        "admin panel",
        "MCP",
    ):
        assert re.search(re.escape(topic), table_section, re.IGNORECASE), topic

    for page in (FRAME_SENSITIVE, NOTEBOOK_SECURITY, ROLES_PAGE):
        assert "sensitive.md" in page.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# BEANI-1592: require_use_database removed from init_beanie and docs
# ---------------------------------------------------------------------------


async def test_require_use_database_is_absent_from_init_and_docs():
    with pytest.raises(TypeError, match="require_use_database"):
        async with init(CatalogItem, require_use_database=True):
            pass
    assert "require_use_database" not in ODM_MULTI_DB.read_text(
        encoding="utf-8"
    )
    assert "require_use_database" not in ODM_INIT.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# BEANI-1593: docs/odm/find.md options list for find_all() and get()
# ---------------------------------------------------------------------------


def test_find_doc_lists_with_deleted_for_get():
    text = ODM_FIND.read_text(encoding="utf-8")
    line = next(
        row
        for row in text.splitlines()
        if row.startswith("`find_all()` takes `fetch_links`.")
    )
    assert "`with_deleted`" in line
