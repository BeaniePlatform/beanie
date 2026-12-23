"""Scenario tests for edge and scale corners:
empty database / non-existent collection operations, cursor/after pagination
stability with ties, nulls, and mid-walk inserts, and Unicode/RTL/emoji +
large (>1 MB) payload round-trip (odm-core.md ODM-74, ODM-76, ODM-78)."""

import pytest

from beanie import Document
from beanie.queries import OnError, ReadResult
from tests.support.database import init

pytestmark = pytest.mark.scenario


class EmptyNote(Document):
    title: str


class ShelfItem(Document):
    name: str
    price: float
    shelf: str | None = None


class LargeArticle(Document):
    title: str
    body: str


async def test_empty_database_operations_succeed_without_namespace_error() -> (
    None
):
    async with init(EmptyNote):
        assert await EmptyNote.find().to_list() == []
        assert await EmptyNote.find_one() is None
        assert await EmptyNote.count() == 0
        assert await EmptyNote.find().exists() is False
        assert await EmptyNote.find().raw().to_list() == []

        collected = await EmptyNote.find(on_error=OnError.COLLECT).to_list()
        assert collected == ReadResult(documents=[], errors=[])

        page = await EmptyNote.find().paginate(limit=10)
        assert page.items == []
        assert page.has_more is False
        assert page.next is None

        delete_result = await EmptyNote.find().delete()
        assert delete_result is not None
        assert delete_result.deleted_count == 0

        assert await EmptyNote.index_names() == []
        assert await EmptyNote.index_usage() == []


async def test_cursor_and_after_pagination_stability_with_ties_nulls_and_inserts() -> (
    None
):
    rows = [
        ("tea", 3.5, "a"),
        ("coffee", 3.5, "b"),
        ("milk", 4.0, None),
        ("cake", 9.0, "a"),
        ("jam", 4.0, "b"),
        ("rice", 1.0, None),
        ("salt", 0.5, "c"),
    ]
    async with init(ShelfItem):
        original_ids = set()
        for name, price, shelf in rows:
            doc = await ShelfItem(name=name, price=price, shelf=shelf).insert()
            original_ids.add(doc.id)

        # Cursor walk by price with mid-walk insert of a lower-priced item
        seen_cursor_ids = []
        page = await ShelfItem.find().sort("price").paginate(limit=2)
        seen_cursor_ids.extend(item.id for item in page.items)
        inserted_mid = await ShelfItem(
            name="water", price=0.1, shelf="z"
        ).insert()

        while page.next is not None:
            page = (
                await ShelfItem.find()
                .sort("price")
                .paginate(limit=2, cursor=page.next)
            )
            seen_cursor_ids.extend(item.id for item in page.items)

        assert len(seen_cursor_ids) == len(original_ids)
        assert set(seen_cursor_ids) == original_ids
        assert inserted_mid.id not in seen_cursor_ids

        # Also insert a raw row missing the "shelf" key entirely
        missing_shelf_insert = (
            await ShelfItem.get_pymongo_collection().insert_one(
                {"name": "sugar", "price": 2.0}
            )
        )
        all_ids = original_ids | {
            inserted_mid.id,
            missing_shelf_insert.inserted_id,
        }

        # Walk by nullable/missing shelf using after=
        seen_after_ids = []
        after_page = await ShelfItem.find().sort("shelf").paginate(limit=2)
        seen_after_ids.extend(item.id for item in after_page.items)
        while after_page.has_more:
            last_item = after_page.items[-1]
            after_page = (
                await ShelfItem.find()
                .sort("shelf")
                .paginate(limit=2, after=last_item.id)
            )
            seen_after_ids.extend(item.id for item in after_page.items)

        assert len(seen_after_ids) == len(all_ids)
        assert set(seen_after_ids) == all_ids


async def test_unicode_rtl_emoji_combining_and_large_payload_round_trip() -> (
    None
):
    unicode_title = "مرحبا 🚀 日本語 e\u0301"
    large_body = ("Beanie-v3-payload-" + unicode_title + "\n") * 30000
    assert len(large_body.encode("utf-8")) > 1_048_576

    async with init(LargeArticle):
        created = await LargeArticle(
            title=unicode_title, body=large_body
        ).insert()

        found = await LargeArticle.find_one(
            LargeArticle.title == unicode_title
        )
        assert found is not None
        assert found.id == created.id
        assert found.title == unicode_title
        assert found.body == large_body

        updated_body = large_body + "tail-🚀-مرحبا"
        found.body = updated_body
        await found.save()

        reloaded = await LargeArticle.get(created.id)
        assert reloaded is not None
        assert reloaded.title == unicode_title
        assert reloaded.body == updated_body
