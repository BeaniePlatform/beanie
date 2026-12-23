"""`paginate()`: the three modes (`skip`, `cursor`, `after`) and the `Page`
model (docs/odm/pagination.md, "The three modes")."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.queries import Page
from tests.support.database import init

pytestmark = pytest.mark.feature

# name, price, shelf: the price repeats, the shelf is missing for some
ROWS = [
    ("tea", 3.5, "a"),
    ("coffee", 3.5, "b"),
    ("milk", 4.0, None),
    ("cake", 9.0, "a"),
    ("jam", 4.0, "b"),
    ("rice", 1.0, None),
    ("salt", 0.5, "c"),
]


class Item(Document):
    name: str
    price: float
    shelf: str | None = None


class Cheap(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    name: str
    price: float


@pytest.fixture
async def database():
    async with init(Item) as database:
        for name, price, shelf in ROWS:
            await Item(name=name, price=price, shelf=shelf).insert()
        yield database


def names(page: Page) -> list[str]:
    return [item.name for item in page.items]


async def walk(query_factory, limit, **first):
    """All the names, page after page, through cursors."""
    seen: list[str] = []
    page = await query_factory().paginate(limit=limit, **first)
    while True:
        seen += names(page)
        if page.next is None:
            return seen
        page = await query_factory().paginate(limit=limit, cursor=page.next)


# ------------------------------------------------------------------ skip


async def test_skip_gives_a_page_with_a_total(database):
    page = await Item.find().sort("name").paginate(limit=3, skip=2)

    assert names(page) == ["jam", "milk", "rice"]
    assert (page.total, page.limit, page.skip) == (7, 3, 2)
    assert page.has_more is True
    assert page.next is not None


async def test_the_last_page_is_short_and_has_no_next(database):
    page = await Item.find().sort("name").paginate(limit=3, skip=6)

    assert names(page) == ["tea"]
    assert page.has_more is False
    assert page.next is None


async def test_a_last_page_that_is_exactly_full_has_no_next(database):
    page = await Item.find().sort("name").paginate(limit=3, skip=4)

    assert names(page) == ["rice", "salt", "tea"]
    assert page.has_more is False
    assert page.next is None

    whole = await Item.find().sort("name").paginate(limit=7)

    assert len(whole.items) == 7
    assert whole.has_more is False
    assert whole.next is None


async def test_skip_counts_the_filtered_query(database):
    page = await Item.find(Item.price > 3).sort("name").paginate(limit=2)

    assert page.total == 5
    assert names(page) == ["cake", "coffee"]


async def test_count_false_leaves_total_empty(database):
    page = await Item.find().sort("name").paginate(limit=2, count=False)

    assert page.total is None
    assert page.has_more is True


async def test_skip_defaults_to_the_first_page(database):
    page = await Item.find().sort("name").paginate(limit=2)

    assert page.skip == 0
    assert names(page) == ["cake", "coffee"]


# ---------------------------------------------------------------- cursor


async def test_cursors_walk_the_whole_list_once(database):
    seen = await walk(lambda: Item.find().sort("price"), 2)

    assert sorted(seen) == sorted(row[0] for row in ROWS)
    assert len(seen) == len(ROWS)


async def test_the_walk_keeps_the_order_with_repeated_prices(database):
    seen = await walk(lambda: Item.find().sort("price"), 2)

    prices = {name: price for name, price, _ in ROWS}
    assert [prices[n] for n in seen] == sorted(prices.values())


async def test_cursors_work_in_descending_order(database):
    seen = await walk(lambda: Item.find().sort("-price"), 3)

    prices = {name: price for name, price, _ in ROWS}
    assert [prices[n] for n in seen] == sorted(prices.values(), reverse=True)
    assert len(seen) == len(ROWS)


async def test_cursors_work_with_two_sort_fields_in_two_directions(database):
    seen = await walk(lambda: Item.find().sort("price", "-name"), 2)

    rows = sorted(ROWS, key=lambda r: (r[1], [-ord(c) for c in r[0]]))
    assert seen == [r[0] for r in rows]


@pytest.mark.parametrize("sign", ["", "-"])
async def test_cursors_walk_over_missing_values(database, sign):
    seen = await walk(lambda: Item.find().sort(f"{sign}shelf"), 2)

    assert len(seen) == len(ROWS)
    assert len(set(seen)) == len(ROWS)


async def test_a_cursor_page_has_no_total_unless_asked(database):
    first = await Item.find().sort("price").paginate(limit=2)

    page = await Item.find().sort("price").paginate(limit=2, cursor=first.next)
    counted = (
        await Item.find()
        .sort("price")
        .paginate(limit=2, cursor=first.next, count=True)
    )

    assert page.total is None
    assert page.skip is None
    assert counted.total == 7


async def test_a_new_document_does_not_break_the_walk(database):
    first = await Item.find().sort("price").paginate(limit=2)
    await Item(name="new", price=0.1).insert()  # sorts before the cursor

    second = (
        await Item.find().sort("price").paginate(limit=2, cursor=first.next)
    )

    assert "new" not in names(second)
    assert names(second) == ["tea", "coffee"]


# ----------------------------------------------------------------- after


async def test_after_continues_from_the_document(database):
    first = await Item.find().sort("price").paginate(limit=3)

    page = (
        await Item.find()
        .sort("price")
        .paginate(limit=3, after=first.items[-1].id)
    )
    by_cursor = (
        await Item.find().sort("price").paginate(limit=3, cursor=first.next)
    )

    assert names(page) == names(by_cursor)


async def test_after_takes_the_id_as_text_too(database):
    first = await Item.find().sort("price").paginate(limit=3)

    page = (
        await Item.find()
        .sort("price")
        .paginate(limit=3, after=str(first.items[-1].id))
    )

    assert names(page) == names(
        await Item.find().sort("price").paginate(limit=3, cursor=first.next)
    )


# ------------------------------------------------------------- the page


async def test_the_query_is_not_changed_by_paginate(database):
    query = Item.find(Item.price > 1).sort("price")
    before = query.to_pipeline()

    await query.paginate(limit=2, skip=1)

    assert query.to_pipeline() == before
    assert len(await query.to_list()) == 5


async def test_a_page_is_a_model_and_serializes(database):
    page = await Item.find().sort("price").paginate(limit=2)

    data = page.model_dump(mode="json")

    assert set(data) == {"items", "total", "limit", "skip", "next", "has_more"}
    assert data["items"][0]["name"] == "salt"
    assert Page[Item].model_json_schema()["title"] == "Page[Item]"


async def test_paginate_works_with_a_projection(database):
    first = await Item.find().sort("price").project(Cheap).paginate(limit=3)
    second = (
        await Item.find()
        .sort("price")
        .project(Cheap)
        .paginate(limit=3, cursor=first.next)
    )

    assert [i.name for i in first.items + second.items] == [
        "salt",
        "rice",
        "tea",
        "coffee",
        "milk",
        "jam",
    ]
