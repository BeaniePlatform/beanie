"""docs/odm/soft-delete.md says what the code does about the names and the
stored key of the mark (findings F4 and F9 of the soft delete area)."""

from pathlib import Path

import pytest

from beanie import Document
from beanie.exceptions import InitError
from tests.support.database import init
from tests.support.process import REPOSITORY

PAGE = Path(REPOSITORY, "docs/odm/soft-delete.md")


class SoftNote(Document):
    deleted_at: str = ""

    class Settings:
        use_soft_delete = True


def _text(lead: str, end: str) -> str:
    """The text of the page from `lead` up to the first of `end`."""
    text = PAGE.read_text("utf-8").replace("\n", " ")
    start = text.index(lead)
    stop = min(
        position
        for position in (text.find(mark, start) for mark in end)
        if position != -1
    )
    return text[start:stop]


def _paragraph(lead: str) -> str:
    (paragraph,) = [
        part
        for part in PAGE.read_text("utf-8").split("\n\n")
        if part.startswith(lead)
    ]
    return paragraph


async def test_the_page_names_the_mode_that_refuses_the_name_deleted_at():
    with pytest.raises(InitError, match="deleted_key"):
        async with init(SoftNote, v2_compatibility=True):
            pass
    sentence = _text(
        "The names `deleted_at` and `revision_id` are never taken by Beanie",
        (". ", ";"),
    )
    assert "v2_compatibility" in sentence


def test_the_vector_paragraph_names_the_stored_key_of_the_mark():
    paragraph = _paragraph("Vector search works on a model with soft delete")
    assert "stored key" in paragraph


def test_soft_delete_and_transactions_pages_document_rolled_back_in_memory_state():
    soft_delete_text = PAGE.read_text("utf-8")
    transactions_text = Path(REPOSITORY, "docs/odm/transactions.md").read_text(
        "utf-8"
    )
    for page_name, text in (
        ("docs/odm/soft-delete.md", soft_delete_text),
        ("docs/odm/transactions.md", transactions_text),
    ):
        lower = text.lower()
        assert "rolled back" in lower or "rollback" in lower, page_name
        assert "beanie_deleted_at" in text, page_name
        assert "refresh()" in text, page_name
        assert ".get(" in text, page_name
