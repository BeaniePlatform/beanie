# Hybrid search

Hybrid search runs several searches and merges them into one list. A typical case is a search by meaning (vector search) together with a search by words (full-text search). A document that ranks high in several searches rises to the top.

Beanie uses the MongoDB stage `$rankFusion` (MongoDB 8.1 or newer, so Atlas, or `mongodb-atlas-local`). It merges the lists with reciprocal rank fusion.

You need a [vector index](vector-search.md) and a [search index](atlas-search.md) on the model. The examples use this model:

```python
from typing import Any

from pydantic import BaseModel

from beanie import Document, DocumentConfig, search
from beanie.fields import (
    RankFusionDetails,
    RankFusionScore,
    SearchIndex,
    VectorIndex,
)


class Product(Document):
    title: str
    category: str = "x"
    embedding: list[float] | None = None

    beanie_config = DocumentConfig(
        search_indexes=[
            VectorIndex(
                name="v",
                path="embedding",
                dimensions=1536,
                similarity="cosine",
                source="title",
                embedder=embedder,
                max_chars=8000,
                filters=["category"],
            ),
            SearchIndex(
                name="default", fields={"title": {"type": "string"}}
            ),
        ]
    )
```

## Merge two searches

Call `rank_fusion()` on the class. Each search is a keyword argument, and its name is the name of that search in the result. `limit` sets the size of the merged list: a whole number of at least 1, as the `limit` of `vector_search()`. `limit=0`, a negative number, `None` and anything that is not a whole number raise `QueryError` with a hint at the call; a limit is never dropped without a word. `rank_fusion()` also accepts optional `session` and `with_deleted` keyword arguments.

```python
products = await Product.rank_fusion(
    semantic=Product.find(Product.category == "shoes").vector_search(
        "cat", path="embedding", limit=3
    ),
    keyword=Product.search(
        search.SearchText("running", path=Product.title)
    ),
    limit=3,
).to_list()
# [running shoes cat, dog running, cat toy]
```

- Each search keeps its own filter (and `vector_search(..., limit=...)` keeps its own `$vectorSearch.limit`).
- You need at least two searches.
- A name must be a plain identifier, such as `semantic`, not `"my search"`.
- A search leg cannot chain `.sort()`, `.skip()`, `.limit()` or `fetch_links`. Set the size of the merged result with the `limit` argument of `rank_fusion()`.
- Pass `session=session` to run inside a transaction.
- A model with soft delete leaves the rows marked as deleted out of every search and out of the merged list. `with_deleted=True` on `rank_fusion()` is given to every search, so the marked rows come back from each of them; a search that was built with `with_deleted=True` keeps it.

## Weights

Give a weight for each search. The searches without a weight count as 1.

```python
products = await Product.rank_fusion(
    semantic=Product.vector_search("cat", path="embedding", limit=3),
    keyword=Product.search(
        search.SearchText("running", path=Product.title)
    ),
    limit=3,
    weights={"semantic": 2, "keyword": 1},
).to_list()
```

A name in `weights` that is not one of the searches raises `SearchDefinitionError` (also `ValueError`).

## Read the scores

Add `RankFusionScore()` to a projection model to get the merged score. Add `RankFusionDetails()` to see how each search contributed.

```python
class ProductRanked(BaseModel):
    title: str
    score: float = RankFusionScore()
    details: dict[str, Any] | None = RankFusionDetails()


results = (
    await Product.rank_fusion(
        semantic=Product.vector_search("cat", path="embedding", limit=3),
        keyword=Product.search(
            search.SearchText("running", path=Product.title)
        ),
        limit=3,
        weights={"semantic": 2, "keyword": 1},
    )
    .project(ProductRanked)
    .to_list()
)

[(item.title, round(item.score, 4)) for item in results]
# [("running shoes cat", 0.0489), ("dog running", 0.0481), ("cat toy", 0.0328)]
```

`item.details` holds the details that MongoDB reports for the item.

## Errors

| Mistake | Error |
|---|---|
| Fewer than two searches | `SearchDefinitionError` (also `ValueError`) |
| A search that is not a `vector_search()` or `search()` query | `SearchDefinitionError` (also `ValueError`) |
| `sort`, `skip`, `limit` or `fetch_links` in a search | `SearchDefinitionError` (also `ValueError`) |
| A name that is not an identifier | `SearchDefinitionError` (also `ValueError`) |
| A weight for an unknown search | `SearchDefinitionError` (also `ValueError`) |
