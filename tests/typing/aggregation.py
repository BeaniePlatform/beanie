from typing import Any, assert_type

from pydantic import BaseModel

from beanie import Document


class Article(Document):
    title: str
    body: str
    slug: str


class ArticleSummary(BaseModel):
    title: str
    views: int


async def aggregate_raw_dicts() -> None:
    direct = await Article.aggregate([]).to_list()
    assert_type(direct, list[dict[str, Any]])

    from_find = await Article.find().aggregate([]).to_list()
    assert_type(from_find, list[dict[str, Any]])


async def aggregate_projected() -> None:
    direct = await Article.aggregate(
        [], projection_model=ArticleSummary
    ).to_list()
    assert_type(direct, list[ArticleSummary])

    from_find = (
        await Article.find()
        .aggregate([], projection_model=ArticleSummary)
        .to_list()
    )
    assert_type(from_find, list[ArticleSummary])
