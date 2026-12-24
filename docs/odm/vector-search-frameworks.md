# Vector search with LangChain and LlamaIndex

> **Support for these libraries is in progress.** Beanie does not ship adapters for LangChain or LlamaIndex yet. This page shows how to use the MongoDB vector stores that those libraries already have, on the collection of a Beanie model. The libraries change quickly, so check the signature of the version you install.

LangChain (`langchain-mongodb`) and LlamaIndex (`llama-index-vector-stores-mongodb`) each have a vector store for MongoDB Atlas. A store keeps the text of a chunk, its vector and some metadata in one document of a collection, and searches the vector index of that collection. It does not need Beanie. Beanie can still own the collection: the model declares the fields and the vector index, and the framework reads and writes the same documents.

Use this when your application already builds on one of these libraries, for example for a retrieval chain, and you want the data to stay a Beanie model.

## One model, one index

Declare the fields the store uses. The names must match the keys you give the store (the defaults of LangChain are `text` and `embedding`):

```python
from typing import Annotated

from beanie import Document, DocumentConfig
from beanie.fields import Vector


class Chunk(Document):
    text: str
    source: str | None = None
    embedding: Annotated[
        list[float] | None,
        Vector(dimensions=1536, similarity="cosine"),
    ] = None

    beanie_config = DocumentConfig(name="chunks")
```

`init_beanie()` creates the vector index `embedding_vector` for the field, as described in [Vector search](vector-search.md). The store needs the name of that index.

## LangChain

The store takes a plain (synchronous) `pymongo` collection, not the async collection that Beanie uses. Make a second client for it with the same connection string:

```python
from langchain_mongodb import MongoDBAtlasVectorSearch
from pymongo import MongoClient

collection = MongoClient(uri)["shop"]["chunks"]

store = MongoDBAtlasVectorSearch(
    collection=collection,
    embedding=embeddings,  # a LangChain embeddings object
    index_name="embedding_vector",
    text_key="text",
    embedding_key="embedding",
)

store.add_texts(
    ["a cat sat", "wild cat"], metadatas=[{"source": "a"}, {"source": "b"}]
)
found = store.similarity_search("cat", k=2)
```

The documents the store writes have the fields of the model (`text`, `embedding`, and each metadata key as a field of its own). Beanie reads them back as `Chunk`:

```python
chunks = await Chunk.find(Chunk.source == "a").to_list()
```

A metadata key is an ordinary field, so declare it on the model (`source` above). A field that is not on the model is kept in the document, and Beanie ignores it when it reads.

## LlamaIndex

The LlamaIndex store takes a `pymongo` client, the names of the database and the collection, and the name of the vector index. The parameter names differ between versions of the package, so look at the signature of the installed one (`help(MongoDBAtlasVectorSearch)`). Give it the database, the collection name of the model (`Chunk.beanie_model.collection_name`), the index name `embedding_vector`, and the keys of the fields (`text`, `embedding`).

## What to know

- **Beanie does not see what the library does.** The store writes straight to the collection. Beanie hooks (`before_event`, `after_event`), state management and soft delete do not run for these writes. For a model with soft delete, a search through the store also returns documents that were marked as deleted, because the store does not know about `_deleted_at`. Add a filter on `_deleted_at` in the store's pre-filter, or search with `Chunk.vector_search()`.
- **Vectors made by Beanie.** If the model has an `embedder` on the index (see [Let Beanie make the vectors](vector-search.md#let-beanie-make-the-vectors)), documents written by the store are not embedded by Beanie. Make the vectors in the library, with the same model and the same dimensions as the index.
- **Atlas is needed.** The vector index and the search work on MongoDB Atlas, or on the `mongodb-atlas-local` image for development.
- **Search with Beanie instead.** Writing with the library and searching with `Chunk.vector_search(vector, path=Chunk.embedding, limit=5)` works too, with a vector you made yourself (`limit` is required). It gives you Beanie filters and models in the answer.
