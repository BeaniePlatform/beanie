# Search

Atlas Search finds documents by words, not by exact values. It handles word forms, typos, phrases and ranking by relevance. Beanie gives you a Python interface for it.

Atlas Search runs on MongoDB Atlas. For development you can use the Docker image `mongodb/mongodb-atlas-local`. A plain MongoDB server does not have it.

This page covers full-text search. For search by meaning with embeddings, see [Vector search](vector-search.md). To combine both, see [Hybrid search](hybrid-search.md).

The examples use this model:

```python
from beanie import Document, DocumentConfig
from beanie.fields import SearchIndex


class Article(Document):
    title: str
    body: str
    year: int = 2020

    beanie_config = DocumentConfig(
        search_indexes=[
            SearchIndex(
                name="default",
                fields={
                    "title": [{"type": "string"}, {"type": "autocomplete"}],
                    "body": {"type": "string"},
                    "year": {"type": "number"},
                },
            )
        ]
    )
```

## Declare a search index

Atlas needs a search index before it can search. Declare it in `Settings.search_indexes` with `SearchIndex`. `init_beanie()` creates it.

| Argument | Meaning |
|---|---|
| `name` | The name of the index. Default is `"default"`. |
| `fields` | Which fields to index and how. Keys are field names, values are Atlas field mappings, such as `{"type": "string"}`. |
| `dynamic` | `True` indexes all fields automatically. |
| `analyzer`, `search_analyzer` | The names of Atlas analyzers. |

You need either `fields` or `dynamic=True`. `SearchIndex(name="x")` raises `SearchDefinitionError` (a `ValueError`) with a hint; a model built from a dict with `model_validate` gets the same error inside pydantic's `ValidationError`.

```python
SearchIndex(name="everything", dynamic=True)
```

An index is built in the background and takes some seconds. To wait until it is ready, start with `wait_for_search_indexes=True`:

```python
await init_beanie(
    database=client.blog,
    document_models=[Article],
    wait_for_search_indexes=True,
)
```

If the index is not ready within `search_index_timeout` seconds (default 300), Beanie raises `SearchIndexTimeoutError`. See [Initialization](init.md).

A server without Atlas Search (a plain MongoDB) refuses a `search()` or `vector_search()` query when it is read. Beanie raises `SearchNotSupportedError`: `search() needs Atlas Search: this server refused the $search stage`, with the hint to use a MongoDB Atlas cluster or `mongodb-atlas-local`; the error of the driver is in `__cause__`. `rank_fusion()` on a server older than MongoDB 8.1 raises the same error with `rank_fusion() needs MongoDB 8.1 or newer`.

## Search

Call `search()` with an operator from `beanie.search`. The results are documents, ordered by relevance.

```python
from beanie import search

articles = await Article.search(
    search.SearchText("cat", path=Article.title)
).to_list()
# [The cat sat, Cat and dog]
```

`path` is a field, or a list of fields:

```python
await Article.search(
    search.SearchText("cat", path=[Article.title, Article.body])
).to_list()
```

### Operators

Every operator inherits from `search.SearchOperator` (`beanie.search.SearchOperator`), which you can use for type annotations or custom operators.

| Operator | What it finds |
|---|---|
| `search.SearchText(query, path=..., fuzzy=...)` | Documents with the words of the query. `fuzzy` allows typos. |
| `search.Phrase(query, path=..., slop=...)` | The words in this order. `slop` allows words in between. |
| `search.Autocomplete(query, path=..., fuzzy=...)` | Words that start with the query. The field needs an `autocomplete` mapping. |
| `search.Compound(must=..., should=..., filters=..., must_not=..., minimum_should_match=...)` | A mix of the other operators. |

```python
# Typos: "cta" finds "cat"
await Article.search(
    search.SearchText("cta", path=Article.title, fuzzy={"maxEdits": 1})
).to_list()

# An exact phrase
await Article.search(
    search.Phrase("cat chases", path=Article.body)
).to_list()
# [Cat and dog]

# The beginning of a word
await Article.search(
    search.Autocomplete("Ca", path=Article.title)
).to_list()
```

### Combine conditions

`Compound` has four lists of clauses:

- `must`: all must match, and they add to the score.
- `should`: they add to the score. `minimum_should_match` sets how many must match.
- `filters`: all must match, they do not change the score.
- `must_not`: none may match.

```python
await Article.search(
    search.Compound(
        must=[search.SearchText("cat", path=Article.body)],
        must_not=[search.SearchText("dog", path=Article.body)],
    )
).to_list()
# [The cat sat]

await Article.search(
    search.Compound(
        should=[search.SearchText("cat", path=Article.title)],
        filters=[{"range": {"path": "year", "gte": 2023}}],
    )
).to_list()
```

### A plain dictionary

Any Atlas Search operator that Beanie does not wrap can be given as a dictionary. It is used as the content of the `$search` stage.

```python
await Article.search(
    {"text": {"query": "birds", "path": "title"}}
).to_list()
```

## Filter with find

Call `search()` on a find query to also filter by normal criteria. Beanie runs the filter after the search.

```python
await Article.find(Article.year >= 2022).search(
    search.SearchText("cat", path=Article.body)
).to_list()
# [Cat and dog]
```

## Read the score

Add `SearchScore()` to a projection model to get the relevance score of each result. A projection model is a plain pydantic model, not a subclass of the document: a subclass of a `Document` is a document of its own that `init_beanie` did not get, so reading the results with it raises `CollectionNotInitializedError`.

```python
from pydantic import BaseModel

from beanie.fields import SearchScore


class ArticleWithScore(BaseModel):
    title: str
    score: float = SearchScore()


results = await Article.search(
    search.SearchText("cat", path=Article.body)
).project(ArticleWithScore).to_list()

[(item.title, item.score) for item in results]
# [("The cat sat", 0.3), ("Cat and dog", 0.3)]
```

## Limit

`limit()`, `skip()` and `sort()` work as on other queries:

```python
await (
    Article.search(search.SearchText("cat", path=Article.body))
    .limit(1)
    .to_list()
)
```

## Count and exists

`count()` and `exists()` look only at the documents the search finds:

```python
query = Article.search(search.SearchText("cat", path=Article.body))
await query.count()   # 2
await query.exists()  # True
```

## Several indexes

If a model has several search indexes, name the one to use with `index=`. Without `index=`, Beanie uses the model's sole declared `SearchIndex` (regardless of its name) when exactly one is declared; if none is declared it uses `"default"`; and if several are declared it uses `"default"` when one exists or raises `SearchIndexNotFoundError` otherwise.

```python
class Note(Document):
    title: str
    text: str

    beanie_config = DocumentConfig(
        search_indexes=[
            SearchIndex(name="everything", dynamic=True),
            SearchIndex(
                name="titles", fields={"title": {"type": "string"}}
            ),
        ]
    )


await Note.search(
    search.SearchText("alpha", path="title"), index="titles"
).to_list()
```

## Limits

- `search()` cannot be combined with `vector_search()` on one query. To use both, see [Hybrid search](hybrid-search.md).
- `init_beanie()` does not drop search indexes that are not in the model unless you pass `allow_index_dropping=True`.
