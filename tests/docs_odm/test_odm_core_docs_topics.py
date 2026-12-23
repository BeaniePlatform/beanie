"""Runnable MongoDB and documentation checks for core ODM and Frame docs topics:
- MQL-free Frame docs and built-in recipes
- Root-only assignment wrapping for Sensitive and LinkList, plus nested BaseModel behavior
- update(), set(), and inc() in 3.0 (Update hooks, no on_conflict, migration example)
- Index dropping best practices in migrations docs
- Cross-database links refusal and usage
"""

import re
import types
from typing import Annotated, Any

import pytest
from bson import DBRef
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from beanie import Document, agg
from beanie.actions import Save, SaveChanges, Update, before_event
from beanie.database import Database, add_database
from beanie.exceptions import (
    ModelError,
    StoredDataError,
    UsageError,
)
from beanie.fields import (
    BackLink,
    Indexed,
    Link,
    LinkList,
    Sensitive,
)
from beanie.operators import Set
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.explore._recipes import builtin_recipes
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    unique_database_name,
)
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
FRAME_RECIPES = DOCS / "frame" / "recipes.md"
FRAME_COLUMNS = DOCS / "frame" / "columns.md"
FRAME_GROUP = DOCS / "frame" / "group.md"
FRAME_REFERENCE = DOCS / "frame" / "reference.md"
ODM_SENSITIVE = DOCS / "odm" / "sensitive.md"
ODM_RELATIONS = DOCS / "odm" / "relations.md"
ODM_UPDATE = DOCS / "odm" / "update.md"
ODM_MIGRATIONS = DOCS / "odm" / "migrations.md"
ODM_MULTI_DB = DOCS / "odm" / "multiple-databases.md"
MIGRATING_GUIDE = DOCS / "project" / "migrating-from-2x.md"
CHANGELOG = DOCS / "project" / "changelog.md"


def _section(path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    assert heading in text, f"Missing heading {heading!r} in {path.name}"
    start = text.index(heading)
    level = heading.split(" ", 1)[0]
    marker = f"\n{level} "
    end = text.find(marker, start + 1)
    return text[start : end if end != -1 else len(text)]


def _python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", text, re.S)


# ---------------------------------------------------------------------------
# Models for Frame MQL-free examples
# ---------------------------------------------------------------------------


class CafeCategory(Document):
    name: str
    parent: str | None = None

    class Settings:
        name = "doc_core_cafe_categories"


class CafeProduct(Document):
    name: str
    category: str
    price: float

    class Settings:
        name = "doc_core_cafe_products"


class ShopBuyer(Document):
    name: str
    country: str

    class Settings:
        name = "doc_core_shop_buyers"


class RecipeCustomer(Document):
    email: str | None = None
    amount: Any = None

    class Settings:
        name = "customers"


class ShopOrder(Document):
    buyer_id: object

    class Settings:
        name = "doc_core_shop_orders"


# ---------------------------------------------------------------------------
# Models for Sensitive and nested BaseModel link examples
# ---------------------------------------------------------------------------


class PlainCardPart(BaseModel):
    pin: Sensitive[str]


class ValidatedCardPart(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    pin: Sensitive[str]


class LinkedNote(Document):
    label: str

    class Settings:
        name = "doc_core_linked_notes"


class NestedLinksPart(BaseModel):
    one: Link[LinkedNote] | None = None
    many: list[Link[LinkedNote]] = []


class NestedBackLinksPart(BaseModel):
    notes: list[BackLink[LinkedNote]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "owner"},
    )


class BackLinkHolder(Document):
    nested: NestedBackLinksPart = Field(default_factory=NestedBackLinksPart)

    class Settings:
        name = "doc_core_backlink_holders"


class NestedLinkHolder(Document):
    nested: NestedLinksPart = Field(default_factory=NestedLinksPart)

    class Settings:
        name = "doc_core_nested_link_holders"


class AccountHolder(Document):
    secret: Sensitive[str]
    card: PlainCardPart
    validated_card: ValidatedCardPart
    notes: list[Link[LinkedNote]] = []

    class Settings:
        name = "doc_core_account_holders"


# ---------------------------------------------------------------------------
# Models for update(), set(), inc() and hooks examples
# ---------------------------------------------------------------------------


class StampedItem(Document):
    name: str
    price: float
    stock: int = 0
    updated_by: str = ""

    @before_event(Update)
    def stamp_on_update(self) -> None:
        self.updated_by = "update-hook"

    @before_event(Save)
    def stamp_on_save(self) -> None:
        self.updated_by = "save-hook"

    class Settings:
        name = "doc_core_stamped_items"


class TrackedStampedItem(Document):
    name: str
    price: float
    updated_by: str = ""

    @before_event(Update)
    def stamp_on_update(self) -> None:
        self.updated_by = "update-hook"

    @before_event(SaveChanges)
    def stamp_on_save_changes(self) -> None:
        self.updated_by = "save-changes-hook"

    class Settings:
        name = "doc_core_tracked_stamped_items"
        use_state_management = True


# ---------------------------------------------------------------------------
# Models for migrations index dropping example
# ---------------------------------------------------------------------------


class IndexedOrder(Document):
    sku: Annotated[str, Indexed(unique=True)]
    status: Annotated[str, Indexed()]

    class Settings:
        name = "doc_core_indexed_orders"


# ---------------------------------------------------------------------------
# Models for cross-database links example
# ---------------------------------------------------------------------------


class TenantRoom(Document):
    label: str

    class Settings:
        name = "doc_core_tenant_rooms"


class TenantGuest(Document):
    name: str
    room: Link[TenantRoom]

    class Settings:
        name = "doc_core_tenant_guests"


# ---------------------------------------------------------------------------
# 1. MQL-free Frame docs and built-in recipes
# ---------------------------------------------------------------------------


async def test_frame_docs_and_recipes_use_mql_free_expressions_and_run():
    async with init(CafeCategory, CafeProduct, ShopBuyer, ShopOrder):
        await CafeCategory(name="drinks", parent=None).insert()
        await CafeCategory(name="coffee", parent="drinks").insert()
        await CafeProduct(name="mocha", category="coffee", price=5.0).insert()
        await CafeProduct(name="latte", category="coffee", price=4.0).insert()
        await CafeProduct(name="drip", category="coffee", price=2.0).insert()
        await CafeProduct(name="steak", category="meat", price=15.0).insert()

        top_two = await (
            CafeProduct.find()
            .frame()
            .with_columns(
                place=agg.Rank().over(
                    partition_by=CafeProduct.category, sort="-price"
                )
            )
            .filter(agg.Col("place") <= 2)
            .sort("category", "place")
            .select("category", "name", "price", "place")
            .to_list()
        )
        assert [
            (row["category"], row["name"], row["place"]) for row in top_two
        ] == [
            ("coffee", "mocha", 1),
            ("coffee", "latte", 2),
            ("meat", "steak", 1),
        ]

        grouped = await (
            CafeProduct.find()
            .frame()
            .group_by("category")
            .agg(total=agg.Sum("price"))
            .filter(agg.Col("total") > 10)
            .sort("-total")
            .to_list()
        )
        assert grouped == [
            {"category": "meat", "total": 15.0},
            {"category": "coffee", "total": 11.0},
        ]

        tom = await ShopBuyer(name="Tom", country="DE").insert()
        ann = await ShopBuyer(name="Ann", country="NL").insert()
        await ShopOrder(buyer_id=ann.id).insert()
        never_ordered = await (
            ShopBuyer.find()
            .frame()
            .lookup(
                ShopOrder, left_on="_id", right_on="buyer_id", as_="orders"
            )
            .filter(agg.Size("orders") == 0)
            .select("name", "country")
            .to_list()
        )
        assert [(row["name"], row["country"]) for row in never_ordered] == [
            (tom.name, "DE")
        ]

        sampled = (
            await CafeProduct.find().frame().sample(2).select("name").to_list()
        )
        assert len(sampled) == 2

        with_ancestors = await (
            CafeProduct.find(CafeProduct.name == "mocha")
            .frame()
            .raw_stage(
                {
                    "$graphLookup": {
                        "from": CafeCategory.get_pymongo_collection().name,
                        "startWith": "$category",
                        "connectFromField": "parent",
                        "connectToField": "name",
                        "as": "ancestors",
                    }
                }
            )
            .select("name", "ancestors")
            .to_list()
        )
        assert len(with_ancestors) == 1
        ancestor_names = {
            row["name"] for row in with_ancestors[0]["ancestors"]
        }
        assert ancestor_names == {"coffee", "drinks"}

    recipes_book = builtin_recipes()
    async with scratch_database("doc_core_recipes") as database:
        await init_on(database, RecipeCustomer)
        await database["customers"].insert_many(
            [
                {"email": "a@example.com", "amount": 10},
                {"email": "b@example.com", "amount": 20},
                {"email": "c@example.com", "amount": "thirty"},
                {"email": None, "amount": 40},
            ]
        )
        runner = QueryRunner(
            DataService(
                database,
                policy=Policy(),
                models={"customers": RecipeCustomer},
            )
        )
        missing_query = recipes_book.expand(
            "missing_rate", {"collection": "customers", "field": "email"}
        )
        (missing_row,) = (await runner.run(missing_query)).page.documents
        assert missing_row["total"] == 4
        assert missing_row["missing"] == 1
        assert missing_row["missing_rate"] == pytest.approx(0.25)

        type_query = recipes_book.expand(
            "type_mix", {"collection": "customers", "field": "amount"}
        )
        type_rows = (await runner.run(type_query)).page.documents
        counts = {row["type"]: row["count"] for row in type_rows}
        assert counts["int"] == 3
        assert counts["string"] == 1

    recipes_text = FRAME_RECIPES.read_text(encoding="utf-8")
    assert '.filter({"place": {"$lte": 2}})' not in recipes_text
    assert '.filter(agg.Col("place") <= 2)' in recipes_text
    assert '.filter({"orders": {"$size": 0}})' not in recipes_text
    assert '.filter(agg.Size("orders") == 0)' in recipes_text

    columns_text = FRAME_COLUMNS.read_text(encoding="utf-8")
    assert '.filter({"total": {"$gt": 10}})' not in columns_text
    assert '.filter(agg.Col("total") > 10)' in columns_text
    assert 'with_columns(shout={"$toUpper": "$name"})' not in columns_text
    assert "agg.Upper(Product.name)" in columns_text

    group_text = FRAME_GROUP.read_text(encoding="utf-8")
    assert '.filter({"total": {"$gt": 10}})' not in group_text
    assert '.filter(agg.Col("total") > 10)' in group_text

    reference_text = FRAME_REFERENCE.read_text(encoding="utf-8")
    assert '.raw_stage({"$sample": {"size": 2}})' not in reference_text
    assert ".sample(" in reference_text
    raw_stages_section = _section(FRAME_REFERENCE, "## Raw stages")
    assert "$sample" not in raw_stages_section
    raw_blocks = _python_blocks(raw_stages_section)
    assert any(
        "$graphLookup" in block and ".raw_stage(" in block
        for block in raw_blocks
    )

    for page in (FRAME_RECIPES, FRAME_COLUMNS, FRAME_GROUP):
        for block in _python_blocks(page.read_text(encoding="utf-8")):
            assert not re.search(r'\.filter\(\{[^)]*"\$', block), (
                f"MQL filter dict still in {page.name}:\n{block}"
            )

    missing_rate_python = recipes_book.get("missing_rate").python
    assert "Op(" not in missing_rate_python
    assert "Avg(When(IsNull(" in missing_rate_python

    type_mix_python = recipes_book.get("type_mix").python
    assert "Op(" not in type_mix_python
    assert "Type(" in type_mix_python


# ---------------------------------------------------------------------------
# 2. Sensitive and LinkList root-only assignment wrapping + nested BaseModel
# ---------------------------------------------------------------------------


async def test_sensitive_doc_explains_root_only_assignment_wrapping():
    async with init(LinkedNote, AccountHolder):
        holder = AccountHolder(
            secret="root-initial",
            card=PlainCardPart(pin="nested-initial"),
            validated_card=ValidatedCardPart(pin="validated-initial"),
        )
        assert isinstance(holder.secret, Sensitive)
        assert isinstance(holder.card.pin, Sensitive)

        holder.secret = "root-updated"
        assert isinstance(holder.secret, Sensitive)
        assert holder.secret.reveal() == "root-updated"

        holder.card.pin = "nested-plain"
        assert type(holder.card.pin) is str
        assert holder.card.pin == "nested-plain"

        holder.card.pin = Sensitive("nested-explicit")
        assert isinstance(holder.card.pin, Sensitive)
        assert holder.card.pin.reveal() == "nested-explicit"

        holder.validated_card.pin = "validated-updated"
        assert isinstance(holder.validated_card.pin, Sensitive)
        assert holder.validated_card.pin.reveal() == "validated-updated"

    section = _section(ODM_SENSITIVE, "## Assignment on nested models")
    assert "root of a `Document`" in section
    assert "validate_assignment=True" in section
    blocks = _python_blocks(section)
    assert blocks, "Expected a nested BaseModel example in sensitive.md"
    combined = "\n".join(blocks)
    assert "(BaseModel):" in combined
    assert "Sensitive(" in combined
    assert "validate_assignment=True" in combined


async def test_relations_doc_explains_root_only_linklist_and_nested_basemodel():
    async with init(LinkedNote, AccountHolder):
        saved_one = await LinkedNote(label="first").insert()

        holder = AccountHolder(
            secret="s",
            card=PlainCardPart(pin="p"),
            validated_card=ValidatedCardPart(pin="vp"),
        )
        holder.notes = [saved_one]
        assert isinstance(holder.notes, LinkList)

    with pytest.raises(ModelError) as nested_link_err:
        async with init(LinkedNote, NestedLinkHolder):
            pass
    assert "NestedLinkHolder.nested.one" in str(nested_link_err.value)
    assert "Link" in str(nested_link_err.value)
    assert "Document" in (nested_link_err.value.beanie_hint or "")

    with pytest.raises(ModelError) as nested_backlink_err:
        async with init(LinkedNote, BackLinkHolder):
            pass
    assert "BackLinkHolder.nested.notes" in str(nested_backlink_err.value)
    assert "BackLink" in str(nested_backlink_err.value)
    assert "Document" in (nested_backlink_err.value.beanie_hint or "")

    section = _section(ODM_RELATIONS, "## Links in a nested BaseModel")
    assert "root of a `Document`" in section
    assert "ModelError" in section
    assert "init_beanie()" in section
    assert "LinkList" in section
    assert "BackLink" in section
    blocks = _python_blocks(section)
    assert blocks, "Expected a nested BaseModel example in relations.md"
    assert any("(BaseModel):" in block for block in blocks)


# ---------------------------------------------------------------------------
# 3. update(), set(), and inc() in 3.0 (hooks, no on_conflict, migration)
# ---------------------------------------------------------------------------


async def test_update_doc_and_migration_guide_explain_on_conflict_removal():
    async with init(StampedItem, TrackedStampedItem):
        item = await StampedItem(name="bar", price=4.0, stock=1).insert()

        await item.update(Set({StampedItem.price: 5.0}))
        assert item.price == 5.0
        assert item.updated_by == ""

        await item.set({StampedItem.price: 6.0})
        assert item.price == 6.0
        assert item.updated_by == ""

        await item.inc({StampedItem.stock: 2})
        assert item.stock == 3
        assert item.updated_by == ""

        await item.update(
            Set({StampedItem.price: 7.0, StampedItem.updated_by: "caller"})
        )
        assert item.updated_by == "caller"

        item.price = 8.0
        await item.save()
        reloaded = await StampedItem.get(item.id)
        assert reloaded is not None
        assert reloaded.updated_by == "save-hook"

        tracked = await TrackedStampedItem(name="baz", price=2.0).insert()
        tracked.price = 3.0
        await tracked.save_changes()
        reloaded_tracked = await TrackedStampedItem.get(tracked.id)
        assert reloaded_tracked is not None
        assert reloaded_tracked.updated_by == "save-changes-hook"

        expected_msg = (
            "on_conflict is not an option of update(), set() or inc() any more: "
            "what an Update action changes in the object is not written, only "
            "what you pass, so nothing can clash."
        )
        expected_hint = "Remove on_conflict from the call."
        for call in (
            lambda: item.update(
                Set({StampedItem.price: 9.0}), on_conflict="raise"
            ),
            lambda: item.set({StampedItem.price: 9.0}, on_conflict="raise"),
            lambda: item.inc({StampedItem.stock: 1}, on_conflict="raise"),
        ):
            with pytest.raises(UsageError) as caught:
                await call()
            assert str(caught.value) == expected_msg
            assert caught.value.beanie_hint == expected_hint

    update_section = _section(
        ODM_UPDATE, "## Actions and update(): side effects only"
    )
    for required in (
        "ActionConflictResolution",
        "OnConflict",
        "action_conflict_resolution",
        "Settings.on_conflict",
        "UpdateConflictError",
        "UPDATE_WINS",
        "ACTION_WINS",
        "RAISE",
        expected_msg,
        expected_hint,
        "migrating-from-2x.md",
    ):
        assert required in update_section, (
            f"Missing {required!r} in docs/odm/update.md"
        )

    blocks = _python_blocks(update_section)
    assert any(
        "2.x" in block and "3.0" in block and "Save" in block
        for block in blocks
    ), "Expected a 2.x-to-3.0 before/after migration code block in update.md"

    migrating_section = _section(
        MIGRATING_GUIDE,
        "### ActionConflictResolution and Settings.action_conflict_resolution",
    )
    assert (
        "../odm/update.md#actions-and-update-side-effects-only"
        in migrating_section
    )


# ---------------------------------------------------------------------------
# 4. Migrations index dropping best practices
# ---------------------------------------------------------------------------


async def test_migrations_doc_index_dropping_best_practices():
    async with init(IndexedOrder):
        indexes = (
            await IndexedOrder.get_pymongo_collection().index_information()
        )
        assert "_id_" in indexes
        assert any(
            spec.get("key") == [("sku", 1)] and spec.get("unique") is True
            for spec in indexes.values()
        )
        assert any(
            spec.get("key") == [("status", 1)] for spec in indexes.values()
        )

    section = _section(ODM_MIGRATIONS, "## Index dropping")
    lower = section.lower()
    assert "final index state" in lower
    assert "rebuild" in lower
    assert "drop-then-create" in lower or (
        "dropped" in lower and "created" in lower
    )
    assert "large collection" in lower or "big collection" in lower

    blocks = _python_blocks(section)
    assert len(blocks) >= 2, (
        "Expected at least two Python examples in Index dropping section"
    )
    assert any(
        "class " in block
        and "(Document):" in block
        and ("Indexed" in block or "indexes" in block)
        for block in blocks
    ), "Expected a migration class example declaring the final index state"
    assert any("index_information()" in block for block in blocks), (
        "Expected a pre-run index_information() listing example"
    )


# ---------------------------------------------------------------------------
# 5. Cross-database links documentation and refusal
# ---------------------------------------------------------------------------


async def test_cross_database_links_docs_and_refusal(cli):
    thrown = await init(TenantRoom, TenantGuest)
    other_name = unique_database_name("doc_core_other")
    client = types.SimpleNamespace(
        main=thrown.database,
        other=cli[other_name],
    )
    expected_hint = (
        "A link reads from the database of its target class: "
        "leave the database out of the reference, or use the database of the class."
    )
    try:
        await add_database(
            client.other, document_models=[TenantRoom, TenantGuest]
        )

        async with Database(client.other):
            room_other = await TenantRoom(label="B1").insert()
            guest_other = await TenantGuest(
                name="Bob", room=room_other
            ).insert()
            fetched_other = await TenantGuest.get(
                guest_other.id, fetch_links=True
            )
            assert fetched_other is not None
            assert isinstance(fetched_other.room, TenantRoom)
            assert fetched_other.room.label == "B1"

        # Cross-database lookup via plain DBRef (no database) + Database(target_db)
        plain_ref = DBRef(
            TenantRoom.get_pymongo_collection().name,
            room_other.id,
        )
        guest_in_main = await TenantGuest(name="Cara", room=plain_ref).insert()
        assert guest_in_main.remembered_database().name == client.main.name
        async with Database(client.other):
            resolved = await Link(plain_ref, TenantRoom).fetch()
            assert isinstance(resolved, TenantRoom)
            assert resolved.label == "B1"
            assert resolved.remembered_database().name == client.other.name

        bad_ref = DBRef(
            TenantRoom.get_pymongo_collection().name,
            room_other.id,
            database=client.other.name,
        )
        expected_fragment = (
            f"Reference {room_other.id} names the database '{client.other.name}', "
            f"but TenantRoom lives in '{client.main.name}'."
        )

        with pytest.raises(ValidationError) as from_ref:
            TenantGuest(name="Ann", room=bad_ref)
        ref_inner = from_ref.value.errors()[0]["ctx"]["error"]
        assert isinstance(ref_inner, ModelError)
        assert str(ref_inner) == expected_fragment
        assert ref_inner.beanie_hint == expected_hint

        bad_link = Link(bad_ref, TenantRoom)
        with pytest.raises(ValidationError) as from_link:
            TenantGuest(name="Ann", room=bad_link)
        link_inner = from_link.value.errors()[0]["ctx"]["error"]
        assert isinstance(link_inner, ModelError)
        assert str(link_inner) == expected_fragment
        assert link_inner.beanie_hint == expected_hint

        # Reading a stored document with a cross-DB DBRef raises StoredDataError
        raw_inserted = await TenantGuest.get_pymongo_collection().insert_one(
            {"name": "StoredBad", "room": bad_ref}
        )
        with pytest.raises(StoredDataError) as stored_err:
            await TenantGuest.get(raw_inserted.inserted_id)
        assert isinstance(stored_err.value.__cause__, ValidationError)
        stored_inner = stored_err.value.__cause__.errors()[0]["ctx"]["error"]
        assert isinstance(stored_inner, ModelError)
        assert str(stored_inner) == expected_fragment
        assert stored_inner.beanie_hint == expected_hint
    finally:
        await thrown.close()
        await cli.drop_database(other_name)

    multi_db_section = _section(ODM_MULTI_DB, "## Links across databases")
    assert "ModelError" in multi_db_section
    assert "StoredDataError" in multi_db_section
    assert "names the database '" in multi_db_section
    assert "lives in '" in multi_db_section
    assert expected_hint in multi_db_section
    assert "breaking change" in multi_db_section.lower()
    assert "../project/changelog.md" in multi_db_section
    assert "../project/migrating-from-2x.md" in multi_db_section
    assert "remembered database" in multi_db_section
    assert "BEANI-" not in multi_db_section
    blocks = _python_blocks(multi_db_section)
    assert any("async with customer_b:" in block for block in blocks), (
        "Expected a Database context block code example in Links across databases"
    )

    relations_text = ODM_RELATIONS.read_text(encoding="utf-8")
    assert "multiple-databases.md#links-across-databases" in relations_text
