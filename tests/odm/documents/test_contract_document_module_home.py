"""`beanie.documents` is the single home of `Document`, `DocType`,
`AsyncDocMethod`, and `MergeStrategy`. The old private compatibility module
`beanie._odm.documents` is deleted (no second path beside the new home)."""

import importlib

import pytest

import beanie.documents
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract


def test_legacy_private_documents_module_is_deleted():
    legacy_file = REPOSITORY / "beanie" / "_odm" / "documents.py"
    assert not legacy_file.exists()
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("beanie._odm.documents")


def test_beanie_documents_is_the_home_of_document_types():
    for name in ("Document", "MergeStrategy"):
        assert name in beanie.documents.__all__
    for name in ("AsyncDocMethod", "DocType", "Document", "MergeStrategy"):
        assert hasattr(beanie.documents, name)
    assert beanie.documents.Document.__module__ == "beanie.documents"
