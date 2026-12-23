"""
Typing check for find/find_one/find_many/find_all on every model kind
(Document, View, soft-delete Document). Run by `pyright` and `mypy`; nothing
executes.
"""

from typing import assert_type

from pydantic import BaseModel

from beanie import Document, View
from beanie._odm.queries.find import FindMany, FindOne


class Article(Document):
    title: str
    body: str
    slug: str


class ArticleProjection(BaseModel):
    title: str
    views: int


class ArticleView(View):
    title: str

    class Settings:
        source = Article
        pipeline = [{"$project": {"title": 1}}]


class SoftArticle(Document):
    title: str

    class Settings:
        use_soft_delete = True


async def check_document_kinds() -> None:
    assert_type(Article.find(), FindMany[Article])
    assert_type(Article.find_many(), FindMany[Article])
    assert_type(Article.find_all(), FindMany[Article])
    assert_type(Article.all(), FindMany[Article])
    assert_type(Article.find_one(), FindOne[Article])
    assert_type(
        Article.find(projection_model=ArticleProjection),
        FindMany[ArticleProjection],
    )
    assert_type(
        Article.find_one(projection_model=ArticleProjection),
        FindOne[ArticleProjection],
    )
    assert_type(await Article.count(), int)


async def check_view_kinds() -> None:
    assert_type(ArticleView.find(), FindMany[ArticleView])
    assert_type(ArticleView.find_many(), FindMany[ArticleView])
    assert_type(ArticleView.find_all(), FindMany[ArticleView])
    assert_type(ArticleView.find_one(), FindOne[ArticleView])
    assert_type(
        ArticleView.find(projection_model=ArticleProjection),
        FindMany[ArticleProjection],
    )
    assert_type(await ArticleView.count(), int)


def check_soft_delete_kinds() -> None:
    assert_type(SoftArticle.find(), FindMany[SoftArticle])
    assert_type(SoftArticle.find_many(), FindMany[SoftArticle])
    assert_type(SoftArticle.find_all(), FindMany[SoftArticle])
    assert_type(SoftArticle.all(), FindMany[SoftArticle])
    assert_type(SoftArticle.find_one(), FindOne[SoftArticle])
    assert_type(
        SoftArticle.find_many(with_deleted=True),
        FindMany[SoftArticle],
    )
    assert_type(
        SoftArticle.find(projection_model=ArticleProjection),
        FindMany[ArticleProjection],
    )
    assert_type(
        SoftArticle.find_many(projection_model=ArticleProjection),
        FindMany[ArticleProjection],
    )
    assert_type(
        SoftArticle.find_one(projection_model=ArticleProjection),
        FindOne[ArticleProjection],
    )
    assert_type(
        SoftArticle.find_many(
            with_deleted=True, projection_model=ArticleProjection
        ),
        FindMany[ArticleProjection],
    )
