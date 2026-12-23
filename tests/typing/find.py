from typing import Any, assert_type

from pydantic import BaseModel

from beanie import Document
from beanie.queries import UpdateOne


class Article(Document):
    title: str
    body: str
    slug: str


class ArticleSummary(BaseModel):
    title: str
    views: int


async def find_to_list() -> None:
    docs = await Article.find().to_list()
    assert_type(docs, list[Article])

    projected = Article.find().project(projection_model=ArticleSummary)
    summaries = await projected.to_list()
    assert_type(summaries, list[ArticleSummary])


async def find_await() -> None:
    docs = await Article.find()
    assert_type(docs, list[Article])

    summaries = await Article.find().project(projection_model=ArticleSummary)
    assert_type(summaries, list[ArticleSummary])


async def find_async_for() -> None:
    async for doc in Article.find():
        assert_type(doc, Article)

    async for summary in Article.find().project(
        projection_model=ArticleSummary
    ):
        assert_type(summary, ArticleSummary)


async def find_one_result() -> None:
    doc = await Article.find_one()
    assert_type(doc, Article | None)

    summary = await Article.find_one().project(projection_model=ArticleSummary)
    assert_type(summary, ArticleSummary | None)


def find_one_update_and_upsert() -> None:
    updated = Article.find_one().update({"$set": {"body": "x"}})
    assert_type(updated, UpdateOne)

    upserted = Article.find_one().upsert(
        {"$set": {"body": "x"}},
        on_insert=Article(title="t", body="b", slug="s"),
    )
    assert_type(upserted, UpdateOne)


async def find_to_pipeline_and_explain() -> None:
    pipeline = Article.find().to_pipeline()
    assert_type(pipeline, list[dict[str, Any]])

    plan = await Article.find().explain("executionStats")
    assert_type(plan, dict[str, Any])
