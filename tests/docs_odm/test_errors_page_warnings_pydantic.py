"""docs/odm/errors.md says what a document built with a wrong value raises
(pydantic's own error, not wrapped) and names the two warnings of
`beanie.exceptions` with the case of each (decision 'rely on pydantic').
The examples of the page are run here."""

import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pydantic
import pytest

from beanie import Document
from beanie.actions import before_field_change
from beanie.exceptions import (
    BeanieError,
    ChangeTrackingWarning,
    StaleEmbeddingWarning,
)
from beanie.fields import VectorIndex
from beanie.operators import Set
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "errors.md"


@dataclass
class _Result:
    embeddings: list[list[float]]


class _Embedder:
    """A structural stand-in for an embedder that answers a fixed vector."""

    async def embed_documents(
        self, documents: str | Sequence[str], *, settings: Any = None
    ) -> _Result:
        texts = [documents] if isinstance(documents, str) else list(documents)
        return _Result([[1.0, 0.0, 0.0] for _ in texts])

    async def embed_query(
        self, query: str | Sequence[str], *, settings: Any = None
    ) -> _Result:
        return await self.embed_documents(query)


def _vector_index() -> VectorIndex:
    return VectorIndex(
        name="errors_page_index",
        path="vector",
        dimensions=3,
        similarity="cosine",
        source="text",
        embedder=_Embedder(),
        on_overflow="truncate",
    )


class Note(Document):
    text: str

    class Settings:
        name = "errors_page_note"


class Watched(Document):
    title: str

    @before_field_change("title")
    def keep(self):
        pass

    class Settings:
        name = "errors_page_watched"


class Embedded(Document):
    text: str
    vector: list[float] | None = None

    class Settings:
        name = "errors_page_embedded"
        search_indexes = [_vector_index()]


def _page() -> str:
    return PAGE.read_text(encoding="utf8")


def test_a_wrong_value_raises_the_error_of_pydantic_not_a_beanie_error():
    with pytest.raises(pydantic.ValidationError) as caught:
        Note(text=1)

    assert not isinstance(caught.value, BeanieError)
    assert isinstance(caught.value, ValueError)
    with pytest.raises(pydantic.ValidationError):
        Note.model_validate({"text": 1})


def test_the_page_says_it_in_a_section():
    text = _page()
    assert "## Errors of pydantic" in text
    section = text[text.index("## Errors of pydantic") :]
    section = section[: section.index("\n## ", 5)]
    assert "pydantic.ValidationError" in section
    assert "not a `BeanieError`" in section
    assert "Note(text=1)" in section


async def test_before_field_change_without_state_management_warns_at_init():
    with pytest.warns(ChangeTrackingWarning, match="use_state_management"):
        async with init(Watched):
            pass


async def test_embedding_without_state_management_warns_at_init():
    with pytest.warns(StaleEmbeddingWarning, match="use_state_management"):
        async with init(Embedded, skip_search_indexes=True):
            pass


async def test_an_update_of_the_source_without_the_vector_warns():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", StaleEmbeddingWarning)
        thrown = await init(Embedded, skip_search_indexes=True)
    try:
        item = await Embedded(text="old").insert()

        with pytest.warns(StaleEmbeddingWarning, match="'text'"):
            await Embedded.find(Embedded.id == item.id).update(
                Set({Embedded.text: "new"})
            )
    finally:
        await thrown.close()


def test_the_page_names_the_two_warnings_and_their_cases():
    text = _page()
    assert "## Warnings" in text
    section = text[text.index("## Warnings") :]
    end = section.find("\n## ", 5)
    section = section if end == -1 else section[:end]
    for needle in (
        "ChangeTrackingWarning",
        "StaleEmbeddingWarning",
        "@before_field_change",
        "use_state_management",
        "UserWarning",
        "warnings.filterwarnings",
    ):
        assert needle in section, needle
