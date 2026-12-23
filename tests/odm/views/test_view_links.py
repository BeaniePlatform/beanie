import pytest

from beanie import Document, View
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Owner(Document):
    rank: int


class Item(Document):
    owner: Link[Owner]


class ItemOwnerView(View):
    owner: Link[Owner]

    class Settings:
        source = Item
        pipeline = [{"$project": {"owner": 1}}]


async def _seed_linked_items() -> None:
    for rank in range(3):
        owner = await Owner(rank=rank).insert()
        await Item(owner=owner).insert()


async def test_view_fetch_all_links_resolves_links_on_fetched_rows() -> None:
    async with init(Owner, Item, ItemOwnerView):
        await _seed_linked_items()

        rows = await ItemOwnerView.find_all().sort("owner").to_list()
        assert len(rows) == 3

        for row in rows:
            await row.fetch_all_links()

        assert all(isinstance(row.owner, Owner) for row in rows)
        assert {
            row.owner.rank for row in rows if isinstance(row.owner, Owner)
        } == {0, 1, 2}


async def test_view_find_with_fetch_links_resolves_links_eagerly() -> None:
    async with init(Owner, Item, ItemOwnerView):
        await _seed_linked_items()

        results = await ItemOwnerView.find(fetch_links=True).to_list()

        assert len(results) == 3
        assert all(isinstance(row.owner, Owner) for row in results)
        assert {
            row.owner.rank for row in results if isinstance(row.owner, Owner)
        } == {0, 1, 2}


async def test_view_find_one_with_fetch_links_resolves_link_eagerly() -> None:
    async with init(Owner, Item, ItemOwnerView):
        await _seed_linked_items()

        row = await ItemOwnerView.find_one(fetch_links=True)

        assert row is not None
        assert isinstance(row.owner, Owner)
        assert row.owner.rank is not None
        assert row.owner.rank in {0, 1, 2}
