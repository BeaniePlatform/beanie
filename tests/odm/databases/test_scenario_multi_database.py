"""End-to-end public-API multi-tenant scenarios from docs/odm/multiple-databases.md.

Uses only public Beanie APIs (`Document`, `add_database`, `use_database`,
`after_event`, `Save`, `Link`, `DatabaseMismatchError`, `PydanticObjectId`).
"""

import asyncio

import pytest

from beanie import Document
from beanie.actions import Save, after_event
from beanie.database import Database, add_database
from beanie.exceptions import DatabaseMismatchError
from beanie.fields import Link, PydanticObjectId
from tests.support.database import (
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.scenario


class PricePlan(Document):
    tier: str
    monthly_price: int


class CustomerOrder(Document):
    reference: str
    plan_id: PydanticObjectId


class CatalogProduct(Document):
    name: str
    price: int


class AuditEntry(Document):
    note: str


class ShopTag(Document):
    name: str


class ShopArticle(Document):
    title: str
    tag: Link[ShopTag] | None = None

    @after_event(Save)
    async def audit_in_caller_database(self) -> None:
        await AuditEntry(note=f"caller:{self.title}").insert()

    @after_event(Save)
    async def audit_in_article_database(self) -> None:
        remembered = self.remembered_database()
        if remembered is not None:
            async with Database(remembered):
                await AuditEntry(note=f"article:{self.title}").insert()


async def test_multi_tenant_customers_share_plans_in_main_database():
    """Each customer reads and writes its own database concurrently while
    looking up shared pricing plans in the main database via a nested block."""
    async with scratch_database("saas_main") as main_db:
        client = main_db.client
        customer_a = client[unique_database_name("saas_cust_a")]
        customer_b = client[unique_database_name("saas_cust_b")]
        try:
            await init_on(main_db, PricePlan, CustomerOrder)
            await add_database(customer_a, document_models=[CustomerOrder])
            await add_database(customer_b, document_models=[CustomerOrder])

            starter = await PricePlan(
                tier="starter", monthly_price=19
            ).insert()
            pro = await PricePlan(tier="pro", monthly_price=99).insert()
            assert starter.id is not None
            assert pro.id is not None

            async def handle_customer_request(
                customer_db, order_ref: str, plan_id: PydanticObjectId
            ) -> tuple[str, int]:
                async with Database(customer_db):
                    order = await CustomerOrder(
                        reference=order_ref, plan_id=plan_id
                    ).insert()
                    loaded = await CustomerOrder.find_one(
                        CustomerOrder.reference == order_ref
                    )
                    assert loaded is not None
                    assert loaded.id == order.id
                    async with Database(main_db):
                        plan = await PricePlan.get(loaded.plan_id)
                        assert plan is not None
                    return loaded.reference, plan.monthly_price

            result_a, result_b = await asyncio.gather(
                handle_customer_request(customer_a, "ORD-A", starter.id),
                handle_customer_request(customer_b, "ORD-B", pro.id),
            )
            assert result_a == ("ORD-A", 19)
            assert result_b == ("ORD-B", 99)

            async with Database(customer_a):
                assert [
                    order.reference
                    for order in await CustomerOrder.find_all().to_list()
                ] == ["ORD-A"]
            async with Database(customer_b):
                assert [
                    order.reference
                    for order in await CustomerOrder.find_all().to_list()
                ] == ["ORD-B"]
        finally:
            await client.drop_database(customer_a.name)
            await client.drop_database(customer_b.name)


async def test_move_data_between_databases_and_refuse_cross_database_save():
    """Copying documents from an old database to a new database requires
    creating new documents in the target block; saving a loaded document in
    another database's block raises DatabaseMismatchError."""
    async with scratch_database("move_old") as old_db:
        client = old_db.client
        new_db = client[unique_database_name("move_new")]
        try:
            await init_on(old_db, CatalogProduct)
            await add_database(new_db, document_models=[CatalogProduct])

            async with Database(old_db):
                await CatalogProduct.insert_many(
                    [
                        CatalogProduct(name="Cocoa", price=4),
                        CatalogProduct(name="Coffee", price=12),
                    ]
                )
                source_items = await CatalogProduct.find_all().to_list()

            async with Database(new_db):
                with pytest.raises(DatabaseMismatchError) as raised:
                    await source_items[0].save()
                assert old_db.name in str(raised.value)
                assert new_db.name in str(raised.value)
                assert "Build a new document" in raised.value.beanie_hint

                await CatalogProduct.insert_many(
                    [
                        CatalogProduct(**item.model_dump(exclude={"id"}))
                        for item in source_items
                    ]
                )
                copied_items = await CatalogProduct.find_all().to_list()

            assert sorted(item.name for item in copied_items) == [
                "Cocoa",
                "Coffee",
            ]
            assert source_items[0].is_same_database(copied_items[0]) is False
        finally:
            await client.drop_database(new_db.name)


async def test_loaded_document_hooks_and_links_follow_documented_rules():
    """A loaded document saves back to its own database, its hooks run in the
    caller's block unless they open `Database(self.remembered_database())`,
    and its links always fetch from the document's own database."""
    async with scratch_database("story_main") as main_db:
        client = main_db.client
        tenant_a = client[unique_database_name("story_a")]
        tenant_b = client[unique_database_name("story_b")]
        models = [AuditEntry, ShopTag, ShopArticle]
        try:
            await init_on(main_db, *models)
            await add_database(tenant_a, document_models=models)
            await add_database(tenant_b, document_models=models)

            async with Database(tenant_a):
                tag_a = await ShopTag(name="from-a").insert()
                article = await ShopArticle(title="Draft", tag=tag_a).insert()
                article = await ShopArticle.get(article.id)
                assert article is not None

            async with Database(tenant_b):
                await ShopTag(id=tag_a.id, name="from-b").insert()

            # Save outside any block: article updates in tenant_a, caller hook
            # writes to main_db, article hook writes to tenant_a.
            article.title = "Published"
            await article.save()

            main_notes = [
                entry.note for entry in await AuditEntry.find_all().to_list()
            ]
            assert main_notes == ["caller:Published"]

            async with Database(tenant_a):
                tenant_a_notes = [
                    entry.note
                    for entry in await AuditEntry.find_all().to_list()
                ]
                saved = await ShopArticle.get(article.id)
                assert saved is not None
                assert saved.title == "Published"
            assert tenant_a_notes == ["article:Published"]

            # Fetch links inside tenant_b block: still reads from tenant_a.
            async with Database(tenant_b):
                await article.fetch_all_links()
            assert isinstance(article.tag, ShopTag)
            assert article.tag.name == "from-a"
        finally:
            await client.drop_database(tenant_a.name)
            await client.drop_database(tenant_b.name)
