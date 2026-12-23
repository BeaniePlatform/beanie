"""Examples of contracts/interface/odm-write-embed.md (#944): embed(),
reembed(), reembed_stale(), with a fake embedder (no network, no Atlas).

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes
`init_beanie(...)`). The search indexes are skipped: they need Atlas, the
fake embedder does not.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from beanie import Document
from beanie.fields import VectorIndex


@dataclass
class Result:
    embeddings: list[list[float]]


@dataclass
class FakeEmbedder:
    """Stands in for a real embedding model: the vector of a text is
    [length, code of the first letter, 0]. It records every call."""

    calls: list[list[str]] = field(default_factory=list)

    async def embed_documents(
        self, documents: str | Sequence[str], *, settings: Any = None
    ) -> Result:
        texts = [documents] if isinstance(documents, str) else list(documents)
        self.calls.append(texts)
        return Result([[float(len(t)), float(ord(t[0])), 0.0] for t in texts])

    async def embed_query(
        self, query: str | Sequence[str], *, settings: Any = None
    ) -> Result:
        return await self.embed_documents(query, settings=settings)


EMBEDDER = FakeEmbedder()


def vector_of(text: str) -> list[float]:
    return [float(len(text)), float(ord(text[0])), 0.0]


def index(**more: Any) -> VectorIndex:
    options: dict[str, Any] = {
        "name": "iface_embed_index",
        "path": "embedding",
        "dimensions": 3,
        "similarity": "cosine",
        "source": "description",
        "embedder": EMBEDDER,
        "on_overflow": "truncate",
    }
    options.update(more)
    return VectorIndex(**options)


class Article(Document):
    description: str | None = None
    note: str = ""
    embedding: list[float] | None = None

    class Settings:
        name = "iface_embed_articles"
        auto_embed = False  # nothing is embedded when the document is written
        search_indexes = [index()]


class Checked(Document):
    description: str | None = None
    embedding: list[float] | None = None
    embedding_hash: str | None = None

    class Settings:
        name = "iface_embed_checked"
        auto_embed = False
        search_indexes = [
            index(name="iface_embed_checked", fingerprint="embedding_hash")
        ]


class Plain(Document):
    description: str = ""

    class Settings:
        name = "iface_embed_plain"


@pytest.fixture(autouse=True)
def _clear():
    EMBEDDER.calls.clear()


# ----------------------------------------------------------------- embed()


async def test_ok_embed_sets_the_vector(fresh):
    await fresh(Article, skip_search_indexes=True)
    article = await Article(description="hello").insert()
    assert article.embedding is None  # auto_embed is off
    await article.embed()  # the text goes to the embedder now
    assert article.embedding == vector_of("hello")
    assert EMBEDDER.calls == [["hello"]]


async def test_ok_embed_does_not_save(fresh):
    await fresh(Article, skip_search_indexes=True)
    article = await Article(description="hello").insert()
    await article.embed()
    assert (await Article.get(article.id)).embedding is None  # not stored
    await article.save()  # follow it with save()
    assert (await Article.get(article.id)).embedding == vector_of("hello")


async def test_ok_embed_refreshes_a_stale_vector(fresh):
    await fresh(Article, skip_search_indexes=True)
    article = await Article(
        description="hello", embedding=[9.0, 9.0, 9.0]
    ).insert()
    await article.embed()  # whether or not the vector is missing or stale
    assert article.embedding == vector_of("hello")


async def test_ok_embed_an_empty_text_is_skipped(fresh):
    await fresh(Article, skip_search_indexes=True)
    article = await Article(description=None).insert()
    await article.embed()
    assert article.embedding is None
    assert EMBEDDER.calls == []  # the embedder was not called


async def test_err_embed_without_a_vector_index_with_a_source(fresh):
    await fresh(Plain, skip_search_indexes=True)
    plain = await Plain(description="x").insert()
    with pytest.raises(ValueError, match="source"):  # a plain ValueError
        await plain.embed()


# --------------------------------------------------------------- reembed()


async def test_ok_reembed_all_documents(fresh):
    await fresh(Article, skip_search_indexes=True)
    await Article.insert_many(
        [Article(description="a"), Article(description="bb")]
    )
    count = await Article.reembed()  # no criteria: all of them
    assert count == 2  # the number of documents whose vector was written
    vectors = {
        a.description: a.embedding for a in await Article.find_all().to_list()
    }
    assert vectors == {"a": vector_of("a"), "bb": vector_of("bb")}


async def test_ok_reembed_with_criteria(fresh):
    await fresh(Article, skip_search_indexes=True)
    first = await Article(description="a", note="one").insert()
    await Article(description="b", note="two").insert()
    count = await Article.reembed(Article.id == first.id)  # like find()
    assert count == 1
    assert (await Article.get(first.id)).embedding == vector_of("a")


async def test_ok_reembed_writes_only_the_vector(fresh):
    await fresh(Article, skip_search_indexes=True)
    article = await Article(description="a", note="one").insert()
    await Article.find(Article.id == article.id).update(
        {"$set": {"note": "edited meanwhile"}}
    )
    await Article.reembed()
    stored = await Article.get(article.id)
    assert stored.embedding == vector_of("a")
    assert stored.note == "edited meanwhile"  # other fields are not touched


async def test_ok_reembed_batch_size(fresh):
    await fresh(Article, skip_search_indexes=True)
    await Article.insert_many([Article(description=f"d{i}") for i in range(5)])
    await Article.reembed(batch_size=2)
    assert [len(call) for call in EMBEDDER.calls] == [2, 2, 1]  # per call


async def test_ok_reembed_skips_documents_without_text(fresh):
    await fresh(Article, skip_search_indexes=True)
    await Article.insert_many(
        [Article(description="a"), Article(description=None)]
    )
    assert await Article.reembed() == 1  # the one without text is skipped


async def test_ok_reembed_in_a_session(fresh):
    database = await fresh(Article, skip_search_indexes=True)
    await Article(description="a").insert()
    async with database.client.start_session() as session:
        await session.start_transaction()
        await Article.reembed(session=session)
        await session.abort_transaction()
    assert (await Article.find_one()).embedding is None  # rolled back


async def test_err_reembed_without_a_vector_index_with_a_source(fresh):
    await fresh(Plain, skip_search_indexes=True)
    with pytest.raises(ValueError, match="source"):
        await Plain.reembed()


# --------------------------------------------------------- reembed_stale()


async def test_ok_reembed_stale_only_changed_text(fresh):
    await fresh(Checked, skip_search_indexes=True)
    fresh_doc = await Checked(description="same").insert()
    stale = await Checked(description="old").insert()
    await Checked.reembed()  # both get a vector and a hash
    await Checked.find(Checked.id == stale.id).update(
        {"$set": {"description": "new text"}}
    )  # changed behind Beanie's back
    EMBEDDER.calls.clear()
    count = await Checked.reembed_stale()
    assert count == 1  # only the document whose text changed
    assert EMBEDDER.calls == [["new text"]]
    assert (await Checked.get(stale.id)).embedding == vector_of("new text")
    assert (await Checked.get(fresh_doc.id)).embedding == vector_of("same")


async def test_ok_reembed_stale_a_document_without_a_hash_gets_it(fresh):
    await fresh(Checked, skip_search_indexes=True)
    doc = await Checked(description="a", embedding=[1.0, 2.0, 3.0]).insert()
    count = await Checked.reembed_stale()  # keeps the vector, adds the hash
    assert count == 1
    stored = await Checked.get(doc.id)
    assert stored.embedding == [1.0, 2.0, 3.0]  # the vector is kept
    assert stored.embedding_hash is not None
    assert EMBEDDER.calls == []  # the embedder was not called


async def test_err_reembed_stale_without_a_fingerprint(fresh):
    await fresh(
        Article, skip_search_indexes=True
    )  # its index has no `fingerprint`
    with pytest.raises(ValueError, match="fingerprint"):
        await Article.reembed_stale()
