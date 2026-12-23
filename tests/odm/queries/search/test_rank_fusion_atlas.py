"""`rank_fusion()` against a real Atlas Search server of MongoDB 8.1 or newer
(docs/odm/hybrid-search.md): a row high in both lists rises, the score and the
details are read with `RankFusionScore()` and `RankFusionDetails()`. Needs
`mongodb/mongodb-atlas-local`."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document, search
from beanie.fields import (
    RankFusionDetails,
    RankFusionScore,
    SearchIndex,
    VectorIndex,
)
from tests.support.database import (
    init,
    require_atlas_search,
    require_server_version,
)
from tests.support.search import eventually

pytestmark = [
    pytest.mark.feature,
    pytest.mark.atlas,
    pytest.mark.mongo_version,
]


class FusionDoc(Document):
    title: str
    category: str = "misc"
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            SearchIndex(name="fusion_text", dynamic=True),
            VectorIndex(
                name="fusion_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            ),
        ]


class RetiredFusionDoc(Document):
    title: str
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            SearchIndex(name="retired_text", dynamic=True),
            VectorIndex(
                name="retired_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at"],
            ),
        ]


class FusionDetailedResult(BaseModel):
    title: str
    score: float = RankFusionScore()
    details: dict[str, Any] = RankFusionDetails()


@pytest.fixture
async def database():
    await require_atlas_search()
    async with init(
        FusionDoc, RetiredFusionDoc, wait_for_search_indexes=True
    ) as database:
        await require_server_version(database.client, (8, 1))
        await FusionDoc.insert_many(
            [
                FusionDoc(title="cat", embedding=[1.0, 0.0, 0.0]),
                FusionDoc(title="dog", embedding=[0.9, 0.1, 0.0]),
                FusionDoc(title="the cat sat", embedding=[0.0, 0.0, 1.0]),
                FusionDoc(title="bird", embedding=[0.0, 1.0, 0.0]),
            ]
        )
        await RetiredFusionDoc.insert_many(
            [
                RetiredFusionDoc(title="cat", embedding=[1.0, 0.0, 0.0]),
                RetiredFusionDoc(
                    title="the cat sat", embedding=[0.9, 0.1, 0.0]
                ),
            ]
        )
        await RetiredFusionDoc.find(RetiredFusionDoc.title == "cat").delete()
        yield database


async def test_a_row_high_in_both_lists_rises_with_score_and_details(database):
    results = await eventually(
        lambda: (
            FusionDoc.rank_fusion(
                limit=10,
                weights={"semantic": 1, "keyword": 1},
                semantic=FusionDoc.vector_search(
                    [1.0, 0.0, 0.0], path="embedding", limit=3
                ),
                keyword=FusionDoc.search(
                    search.SearchText("cat", path="title")
                ),
            )
            .project(FusionDetailedResult)
            .to_list()
        ),
        lambda rows: len(rows) >= 3,
        "the indexes did not see the documents",
    )

    assert results[0].title == "cat"
    assert {r.title for r in results} >= {"cat", "dog", "the cat sat"}
    assert all(r.score > 0 for r in results)
    assert set(results[0].details) >= {"value", "description"}


async def test_count_and_exists_look_at_the_merged_rows(database):
    def fused():
        return FusionDoc.rank_fusion(
            limit=2,
            semantic=FusionDoc.vector_search(
                [1.0, 0.0, 0.0], path="embedding", limit=3
            ),
            keyword=FusionDoc.search(search.SearchText("cat", path="title")),
        )

    await eventually(
        fused().count,
        lambda count: count == 2,
        "the indexes did not see the documents",
    )

    assert await fused().exists() is True


async def test_with_deleted_the_rows_marked_as_deleted_come_back(database):
    def fused(**options):
        return RetiredFusionDoc.rank_fusion(
            limit=10,
            semantic=RetiredFusionDoc.vector_search(
                [1.0, 0.0, 0.0], path="embedding", limit=3
            ),
            keyword=RetiredFusionDoc.search(
                search.SearchText("cat", path="title")
            ),
            **options,
        ).to_list()

    visible = await eventually(
        fused,
        lambda rows: len(rows) >= 1,
        "the indexes did not see the documents",
    )
    everything = await eventually(
        lambda: fused(with_deleted=True),
        lambda rows: len(rows) >= 2,
        "the indexes did not see the deleted document",
    )

    assert [row.title for row in visible] == ["the cat sat"]
    assert {row.title for row in everything} == {"cat", "the cat sat"}
