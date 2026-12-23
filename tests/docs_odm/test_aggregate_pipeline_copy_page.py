"""docs/odm/aggregate.md, "Your own pipeline": the page says that the query
keeps a copy of the stages (BEANI-1968), and what it says is true."""

from typing import Any

import pytest

from beanie import Document
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "aggregate.md"


class AgProduct(Document):
    category: str
    price: float

    class Settings:
        name = "doc_ag_pipeline_copy"


@pytest.fixture
async def products(fresh: Any) -> None:
    await fresh(AgProduct)
    await AgProduct.insert_many(
        [
            AgProduct(category="chocolate", price=3.0),
            AgProduct(category="chocolate", price=5.0),
            AgProduct(category="meat", price=40.0),
        ]
    )


def test_the_page_says_the_query_keeps_a_copy_of_the_stages() -> None:
    text = PAGE.read_text(encoding="utf8")
    assert "keeps a copy of the stages" in text
    assert "call `aggregate()` again" in text


async def test_what_the_page_says_about_the_copy_is_true(
    products: None,
) -> None:
    pipeline: list[dict[str, Any]] = [
        {"$group": {"_id": "$category", "total": {"$sum": "$price"}}}
    ]
    query = AgProduct.aggregate(pipeline)
    pipeline[0]["$group"]["total"] = {"$sum": 1}
    pipeline.append({"$limit": 1})
    found = {row["_id"]: row["total"] for row in await query.to_list()}
    assert found == {"chocolate": 8.0, "meat": 40.0}
    again = await AgProduct.aggregate(pipeline).to_list()
    assert len(again) == 1
