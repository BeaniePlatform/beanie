"""BEANI-1715 (decision 744 A): `DocumentState` is unhashable on purpose, and
docs/odm/state-management.md says so."""

import pytest

from beanie import Document
from beanie._odm.state import DocumentState
from tests.support.process import REPOSITORY


class HashNote(Document):
    name: str = ""

    class Settings:
        name = "doc_hash_note"
        use_state_management = True


def test_the_state_is_unhashable_by_an_explicit_rule():
    assert DocumentState.__hash__ is None
    state = HashNote(name="a").beanie_state
    with pytest.raises(TypeError):
        hash(state)
    with pytest.raises(TypeError):
        {state}


def test_the_page_says_so():
    page = REPOSITORY / "docs" / "odm" / "state-management.md"
    text = page.read_text(encoding="utf8")
    assert "`hash(doc.beanie_state)` raises `TypeError`" in text
