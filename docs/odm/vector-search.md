# Vector search

Vector search finds documents by meaning. Each document has a vector, a list of numbers made from its text by an embedding model. Texts with similar meaning get similar vectors. A search takes a vector, or a text that Beanie turns into a vector, and returns the nearest documents.

Vector search runs on MongoDB Atlas. For development you can use the Docker image `mongodb/mongodb-atlas-local`. Install the helpers with `pip install "beanie[vector]"`. To call a provider, add its extra: `vector-openai`, `vector-cohere`, `vector-voyageai`, `vector-google`, `vector-bedrock`, or `vector-sentence-transformers`.

There are three ways to get vectors into your documents:

1. You make the vectors and store them yourself.
2. Beanie makes them with an embedding provider when you write a document.
3. Atlas makes them itself, with an automated embedding index.

## Declare a vector field

The shortest way is the `Vector` annotation on a `list[float]` field:

```python
from typing import Annotated

from beanie import Document
from beanie.fields import Vector, VectorFilter


class Product(Document):
    title: str
    category: Annotated[str, VectorFilter()]
    embedding: Annotated[
        list[float] | None,
        Vector(dimensions=3, similarity="cosine"),
    ] = None
```

`init_beanie()` creates the index on start. The index is named `<field>_vector`, here `embedding_vector`.

`Product.search_indexes()` returns the search indexes of the model as `init_beanie()` builds them: the ones of `Settings.search_indexes` and of `Vector` annotations, in declaration order, as `VectorIndex`, `AutoEmbedIndex` and `SearchIndex` objects with `name` and `filters`. They are copies, and changing one changes nothing. For a model with [soft delete](soft-delete.md) the stored deleted key is already in the `filters` of every vector index; a model without soft delete gets no extra filter.

A definition that cannot work is refused when it is made: `dimensions` below 1, an empty `name` or `path`, and `filters` given as one string (it would be split into letters; write `filters=["category"]`). `Vector(...)`, `Embedded(...)` and `VectorIndex(...)` raise pydantic `ValidationError`; `Embedded` takes the embedder as a keyword, `Embedded(embedder=..., dimensions=..., similarity=...)`.

You can also list the index in `Settings.search_indexes` with `VectorIndex`. The result is the same index:

```python
from beanie import Document, DocumentConfig
from beanie.fields import VectorIndex


class Product(Document):
    title: str
    embedding: list[float] | None = None

    beanie_config = DocumentConfig(
        search_indexes=[
            VectorIndex(
                name="embedding_vector",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]
    )
```

| Option | Meaning |
|---|---|
| `dimensions` | The length of the vectors. It must match your embedding model. |
| `similarity` | How to compare vectors: `"cosine"`, `"euclidean"` or `"dotProduct"`. |
| `filters` | Fields that you can use to filter before the search. |
| `source`, `embedder` | Make the vectors with Beanie, see below. |
| `fingerprint` | The field that holds a hash of the text, see below. |
| `max_chars` | Cuts the text by characters before it is sent to the embedder. `0` means never cut. Needed with an embedder, see below. |
| `truncator` | A function `str -> str` that cuts the text your way, for example by tokens. It runs before `max_chars`. |
| `on_overflow` | Passed to the provider as its `truncate` setting: `"truncate"` or `"error"`. Only some providers use it. OpenAI does not. |

Both forms can be used together. The same name with the same definition is one index. The same name with a different definition is an error at start.

## Search

Pass a vector to `vector_search()`:

```python
products = await Product.vector_search(
    [1.0, 0.0, 0.0],
    path=Product.embedding,
    limit=2,
).to_list()
```

| Argument | Meaning |
|---|---|
| `path` | The vector field. |
| `limit` | How many nearest documents to return: a whole number of at least 1 (anything else is a `QueryError` at the call, not an error of the server later). |
| `num_candidates` | How many candidates Atlas checks before it picks the `limit` best. A larger number is more exact and slower. A whole number that is not below `limit`, or a `QueryError`. Without it, Atlas does an exact search. |

Results come back from the nearest to the farthest.

Call `vector_search()` once per query, on the query that holds the filter. A second call on the same query is a `QueryError`: it would build a new stage without the filter of the first.

The order matters: put the criteria before `vector_search()`. `find(criteria)` after `vector_search()` is a `QueryError`, because the criteria would run after the search and leave fewer rows than `limit`. `find()` without criteria (for `sort`, `limit` or `session`) is fine after it.

### Filter before the search

Fields marked with `VectorFilter()` (or listed in `filters`) can be used in a find query. The search then looks only at the matching documents.

```python
wild = await Product.find(Product.category == "wild").vector_search(
    [1.0, 0.0, 0.0],
    path=Product.embedding,
    limit=5,
).to_list()
```

`VectorFilter()` adds the field to every vector index of the model. `VectorFilter(index="name")` adds it to one index.

### Read the score

Add `VectorSearchScore()` to a projection model:

```python
from pydantic import BaseModel

from beanie.fields import VectorSearchScore


class ProductWithScore(BaseModel):
    title: str
    score: float = VectorSearchScore()


results = await Product.vector_search(
    [1.0, 0.0, 0.0], path=Product.embedding, limit=3
).project(ProductWithScore).to_list()

[(item.title, item.score) for item in results]
# [("a cat sat", 1.0), ("wild cat", 1.0), ("cat and dog", 0.854)]
```

### Documents similar to one document

`find_similar()` takes the vector that a document already has and returns the nearest other documents. The document itself is left out.

```python
product = await Product.find_one(Product.title == "a cat sat")
similar = await product.find_similar(limit=2).to_list()
```

If the model has several vector indexes, pass `path=`. The path may be nested (`meta.embedding`). `limit` is at least 1. For a class of a family the search stays in the class; pass `with_children=True` to search the child classes too (the class id must be one of the `filters` of the index, as for any filter).

`count()` and `exists()` look only at the documents the search returns, so `count()` on a query with `limit=5` is at most 5.

### Errors of a vector search

A filter on a field that the index does not list raises `VectorFilterNotAllowedError` (a `UsageError`), before anything is sent. Name the field in `filters=` of the index, or leave it out of the filter:

```python
VectorIndex(
    name="v",
    path="embedding",
    dimensions=3,
    similarity="cosine",
    filters=["category"],
)

Product.find(Product.category == "shoes").vector_search(
    vector, path=Product.embedding, limit=5
)  # fine
Product.find(Product.title == "cat").vector_search(
    vector, path=Product.embedding, limit=5
)
# VectorFilterNotAllowedError: Filter field(s) ['title'] are not declared in vector index 'v's filters=['category'] ...
```

A `path` that no index of the model declares raises `VectorIndexNotFoundError`. It is a `NotFoundError`. The same happens with `find_similar(path="nope")`. The error says that the model declares no entry in `Settings.search_indexes` with that path; it is about the declaration in your class, not about what exists in the database.

A vector whose length does not match the `dimensions` of the index raises `EmbeddingDimensionError` (a `UsageError`) before MongoDB is queried, for `vector_search()`, `find_similar()` (for example on a document whose vector is `[]`), and when an embedder returns vectors with the wrong length.

## Let Beanie make the vectors

To make Beanie embed a text field when you write a document, give the index a `source` (the text field) and an `embedder`.

```python
class Product(Document):
    title: str
    embedding: Annotated[
        list[float] | None,
        Vector(
            dimensions=1536,
            similarity="cosine",
            source="title",
            embedder=embedder,
            max_chars=8000,
        ),
    ] = None
```

Now `insert()`, `save()` and `replace()` fill `embedding` from `title`. Search with a text, and Beanie embeds the query with the same embedder:

```python
await Product.vector_search(
    "running shoes", path=Product.embedding, limit=5
).to_list()
```

Every run of a text search calls the embedder again, and each call is one request to the embedding provider: `to_list()`, `first_or_none()`, iteration, and a second run of the same query object. The query never changes, so it does not keep the vector. To pay for one call only, run `ready = await query.resolve_query_text()` once and run `ready` as often as you like; it makes no call.

Declare the vector field as `list[float] | None = None`. A field with the default `[]` counts as a vector that already exists, and Beanie does not fill it.

### Long texts

Every embedding model accepts only a limited text. An index with an `embedder` must say what happens to a text that is too long. There is no default. If you set none of `max_chars`, `truncator` and `on_overflow`, creating `VectorIndex` raises pydantic's `ValidationError` (also `ValueError`, wrapping `SearchDefinitionError` in `.errors()[0]["ctx"]["error"]`).

```python
VectorIndex(
    name="v",
    path="vec",
    dimensions=3,
    similarity="cosine",
    source="title",
    embedder=embedder,
)
# ValidationError (wraps SearchDefinitionError): VectorIndex 'v' has an embedder, so it must say what happens ...
```

Choose one or more of these:

```python
# cut by characters, always works with any provider
VectorIndex(..., source="title", embedder=embedder, max_chars=8000)

# cut your own way, for example by tokens
VectorIndex(..., source="title", embedder=embedder, truncator=my_cut)

# let the provider decide, if it supports it
VectorIndex(..., source="title", embedder=embedder, on_overflow="truncate")
```

`max_chars=0` means "do not cut at all". It is a choice you make on purpose, and a text that is too long then fails in the provider.

`truncator` is a function from `str` to `str`. It runs first, and `max_chars` runs after it. `on_overflow` is sent to the provider as its `truncate` setting. Cohere, Voyage and Google use it. OpenAI has no such setting and ignores it, so a long text fails with an error from OpenAI. With OpenAI, use `max_chars` or `truncator`.

The same three options exist on `Vector(...)` and `Embedded(...)`. Beanie applies the cut everywhere the text goes to the embedder: when you write, in `embed()`, `reembed()` and `reembed_stale()`, for text queries and in the worker. The fingerprint hash is made from the text after the cut, so a change that falls in the cut part does not trigger a new paid embedding.

### The embedder

An embedder is any object with two async methods, `embed_documents(documents)` and `embed_query(query)`. Each returns an object with an `embeddings` list: one vector for each text. The `Embedder` of [pydantic-ai](https://ai.pydantic.dev/) fits as it is:

```python
from pydantic_ai import Embedder

embedder = Embedder("openai:text-embedding-3-small")
```

You can also write your own:

```python
from dataclasses import dataclass


@dataclass
class Result:
    embeddings: list[list[float]]


class WordEmbedder:
    """A toy embedder that counts the words cat, dog and bird."""

    words = ["cat", "dog", "bird"]

    def _vector(self, text: str) -> list[float]:
        vector = [float(text.lower().count(word)) for word in self.words]
        return vector if any(vector) else [0.01, 0.01, 0.01]

    async def embed_documents(self, documents, *, settings=None):
        return Result([self._vector(text) for text in documents])

    async def embed_query(self, query, *, settings=None):
        return Result([self._vector(query)])
```

### Switch automatic embedding off

`auto_embed` is a setting of the class, with `Settings.auto_embed = True` by default. With `auto_embed = False` Beanie never calls the embedder when you write: `insert()`, `save()`, `replace()`, `insert_many()` and queued writes leave the vector as you gave it. Use it when you make the vectors yourself or in another process.

```python
class Product(Document):
    title: str
    embedding: list[float] | None = None

    beanie_config = DocumentConfig(
        auto_embed=False,
        search_indexes=[
            VectorIndex(
                name="v",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                source="title",
                embedder=embedder,
                max_chars=8000,
            )
        ],
    )


product = await Product(
    title="cat"
).insert()  # embedder not called, product.embedding is None
await product.embed()  # now it is called
await product.save()
await Product.reembed()  # the whole collection, in batches
```

`embed()` and `reembed()` work whatever `auto_embed` says. An update that changes the text without loading the document warns with `StaleEmbeddingWarning` only when `auto_embed` is on.

### Changed text

When the text changes, the vector must change too. Beanie notices the change in these cases:

- You turn on [state management](state-management.md). Beanie then sees that the text field changed.
- You give the index a `fingerprint`. This is the name of a `str` field where Beanie stores a hash of the text. On each write, Beanie embeds again if the hash of the current text is different. It works without state management.

```python
class Doc(Document):
    title: str
    vec: list[float] | None = None
    title_hash: str | None = None

    beanie_config = DocumentConfig(
        search_indexes=[
            VectorIndex(
                name="v",
                path="vec",
                dimensions=3,
                similarity="cosine",
                source="title",
                embedder=embedder,
                max_chars=8000,
                fingerprint="title_hash",
            )
        ]
    )
```

Without state management and without a fingerprint, Beanie only fills a missing vector and warns about it with `StaleEmbeddingWarning` at start.

### A text that becomes empty

When the text of an embedded field becomes empty (`""`, only spaces, or `None`) and the document is written with `save()`, `replace()` or `save_changes()`, the vector and the fingerprint become `None`. A vector search then no longer finds the document by its old text. Beanie must be able to tell that the text was there before:

- With state management on, the saved baseline shows it: the text changed and the vector did not. A vector that you write in the same save stays, also when the index has a `fingerprint`.
- Without state management, the stored `fingerprint` shows it: it is the hash of a text that is not there any more.
- Without either, nothing is known and the vector stays, as a vector you wrote yourself.

The embedding worker does the same for a change that it sees in the change stream: when an update or a replace empties the text of a row that has a vector, and the change does not write the vector, the worker writes `None` to the vector and the fingerprint (only if the row still holds that empty text). An insert or a replace has no baseline, so only a stored fingerprint shows that the vector came from a text. A row that was empty from the start is left alone.

A document that was empty from the start is not touched (an `insert()` or `insert_many()` never clears an explicit vector or fingerprint), and neither is a class with `auto_embed = False`. `embed()` on one document never clears a vector. `reembed()` makes the vectors match the texts, so a row with no text and a vector gets `None` in both fields; `reembed_stale()` does it for a row whose stored fingerprint describes a text that is not there. Both count the rows they write.

### Changes that Beanie does not see

Updates on a query, such as `Doc.find(...).update(...)`, and writes from other programs change the text without a new vector. Fix this in one of three ways:

```python
await Doc.reembed()  # embed all documents again
await Doc.reembed(Doc.title != "")  # only the matching ones
await (
    Doc.reembed_stale()
)  # only those whose hash differs (needs a fingerprint)

doc = Doc(title="cat dog")
await doc.embed()  # embed one document now
```

`reembed()` and `reembed_stale()` work in batches (`batch_size`, default 100) and return the number of documents written.

To keep vectors current all the time, run an embedding worker. It follows the changes of the collection and embeds the changed texts. It needs a replica set or Atlas. Run exactly one worker for each collection.

```python
from beanie.embedding_worker import run_embedding_worker

await init_beanie(database=db, document_models=[Doc])
await run_embedding_worker(Doc)     # runs until you cancel it
```

When the provider fails, the worker repeats the call (`retries`, default 3, with 0.5, 1 and 2 seconds between the tries) only for a network error, a timeout, a rate limit (HTTP 429, 408, 409) or a server error (5xx). Any other error, a bug in your embedder or a refusal such as a wrong key (401), stops the worker at once with that error.

From a shell, the same worker is a command of `beanie`:

```
beanie embedding-worker myapp.models:Product \
    --connection-string-env MONGODB_URI --database shop
```

The connection string comes from only one of `--connection-string`, `--connection-string-env NAME`, or `--connection-string-file PATH` (passing more than one raises a usage error); otherwise it falls back to `BEANIE_URI` and its aliases (`--connection-string` shows the password in the process list, so prefer the other two). The database comes from `--database`, then `BEANIE_DB` (also `BEANIE_DB_NAME` and `BEANIE_DATABASE_NAME`), then the database in the connection string. `--batch-size` (default 32), `--max-wait` (default 2.0), `--retries` (default 3) and `--lease-seconds` (default 30.0) are the options of the same names of `run_embedding_worker`. `--connect-timeout-ms` (default 10000) is how long to wait for the server. A wrong model name, a missing connection string or database, or a bad value stops the command with one line of message and one line of hint, before anything connects.

One text that the provider refuses for good does not stop the worker. When the provider answers a batch with `ValueError` or HTTP 400, 413 or 422, the worker splits the batch in halves until the refused text stands alone, embeds the other texts, and writes the `_id` of the refused document to the document `<collection>:failed` in the `_beanie_embedding_worker` collection (field `ids`, each id once, with `last_error` and `updated_at`; the text itself is not kept). The warning in the log names the id as well. Fix or delete the document and remove its id from the list; a changed text is embedded again when it is saved. If every text of a batch is refused, the cause is the request or the model name and not one text: the worker stops with the error and writes no list. The same happens when the texts of five flushes in a row are all refused one by one (documents that arrive singly), so a provider that answers 400 to everything cannot fill the list for ever.

A second worker on the same collection stops at once with `EmbeddingWorkerRunningError`: the running worker holds a lease, a document in the `_beanie_embedding_worker` collection that it renews in the background. If the process dies, the lease ends by itself after `lease_seconds` (default 30), and a new worker can start. A worker that loses its lease (for example after a long pause of the process) stops too, so no change is embedded twice. A renewal that fails for another reason (the server is not reachable, an election) is repeated every `lease_seconds / 10` seconds; when no renewal has worked for `lease_seconds` (a call that does not answer counts as failed at that moment), the worker stops with `EmbeddingWorkerRunningError` and the driver error as its cause, never silently.

Without a `fingerprint` on the index, the worker finds a stale vector only in an update that changes the text and not the vector. A document that is inserted or replaced from outside with its old vector and a new text looks up to date. Set `fingerprint` if that can happen; the worker logs a warning at start for an index without one.

The worker remembers where it stopped, so a restart continues from there. The position is saved as soon as the change stream opens, so a change made right after the start is not lost when the first run fails. If the server says that position is gone (change stream error 286, 280 or 136, the worker was down longer than the history is kept), an index with a `fingerprint` is brought up to date with `reembed_stale()`, and an index without one stops the worker with `EmbeddingResumeLostError`. Any other server error, for example missing permissions or a primary election, is raised as it is and the saved position is kept, so a restart does not start a full re-embedding.

### The options of the worker

```python
await run_embedding_worker(Product, batch_size=32, max_wait=2.0, retries=3,
                           started=None, lease_seconds=30)
```

| Option | Default | Meaning |
|---|---|---|
| `batch_size` | 32 | Stale documents embedded in one call to the provider. A whole number, at least 1. |
| `max_wait` | 2.0 | Seconds that a change waits for other changes to join its batch. A number, at least 0. |
| `retries` | 3 | How often a failing call is repeated (see above). A whole number, at least 0. |
| `started` | none | An `asyncio.Event` that is set when the change stream is open. Wait for it in a test or a start-up script. |
| `lease_seconds` | 30 | How long the lease lasts when it is not renewed. At least 1 and at most one year. |

A value out of range raises `UsageError` before anything runs, and so does a model that has no `VectorIndex` with a `source` and an `embedder` (the error is a `SearchDefinitionError`).

### The command and a missing package

`beanie embedding-worker` takes the model as `module:Class` and checks it before it connects. It stops with one line and a non-zero exit code when the model is not given as `module:Class`, when the module cannot be imported (`cannot import the module 'myapp.models' of myapp.models:Product`, with the import error), when the module has no such name, or when the name is not a Beanie `Document` (`myapp.models:Product is not a Beanie Document`). The same range checks as in the table apply to `--batch-size`, `--max-wait`, `--retries` and `--lease-seconds`.

If a package that your embedder needs is not installed, the worker stops with `a package the worker needs is missing: ` and the name of the package. `pydantic-ai` is not needed for the worker itself: with your own embedder, a network error, a timeout or an HTTP transport error is still repeated, and any other error stops the worker as described above.

### A text field with its vector: Embedded

`Embedded` puts a text field and its vector together in one line. Beanie adds two fields to the stored document: `<field>_embedding` and `<field>_embedding_hash`, and creates a vector index named `<field>_embedded` by default (not `<field>_vector`). You can customize those with optional `name`, `vector_field`, `hash_field`, and `filters` arguments.

```python
from beanie.fields import Embedded


class Note(Document):
    description: Annotated[
        str, Embedded(
            embedder=embedder,
            dimensions=1536,
            similarity="cosine",
            max_chars=8000,
        )
    ]
```

```python
await Note(description="a cat").insert()
# stored: {"description": "a cat", "description_embedding": [...], "description_embedding_hash": "..."}

await Note.vector_search(
    "kitten", path="description_embedding", limit=3
).to_list()
```

The generated fields are not known to type checkers. If you want typed access, use the explicit `VectorIndex` form.

## Let Atlas make the vectors

With an automated embedding index, Atlas makes and updates the vectors itself, for writes from any program. No vector field is stored on your document and you need no embedder. You search with a text.

```python
from beanie import Document, DocumentConfig
from beanie.fields import AutoEmbedIndex


class Product(Document):
    description: str

    beanie_config = DocumentConfig(
        search_indexes=[
            AutoEmbedIndex(
                name="auto", path="description", model="voyage-4"
            )
        ]
    )


await Product.vector_search(
    "running footwear", path=Product.description, limit=5
).to_list()
```

`model` is one of the Voyage AI models that Atlas offers. `AutoEmbedIndex` also accepts `filters=[...]` (and `VectorFilter()` annotations on fields attach to it automatically). This needs Atlas, or a self-managed MongoDB Community 8.2 or newer. It does not work on `mongodb-atlas-local`.

## With LangChain and LlamaIndex

The vector stores of LangChain and LlamaIndex can work on the collection of a Beanie model. See [Vector search with LangChain and LlamaIndex](vector-search-frameworks.md).

## Limits

- If the vector you search with does not have the number of dimensions of the index, `EmbeddingDimensionError` is raised at the call, before MongoDB is asked. This happens, for example, with `find_similar(limit=5)` on a document whose vector is an empty list `[]`.
- `vector_search()` cannot be combined with `search()` on one query. To use both, see [Hybrid search](hybrid-search.md).
