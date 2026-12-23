"""docs/batteries/cache.md and docs/odm/cache.md: document client validation
at construction, custom backend/client protocol methods and `LRUCache.create_key`,
and `clear_cache()` raising `CacheBackendError` for all backends."""

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

BATTERIES_PAGE = REPOSITORY / "docs" / "batteries" / "cache.md"
ODM_PAGE = REPOSITORY / "docs" / "odm" / "cache.md"


def test_batteries_cache_page_documents_client_validation_at_construction():
    text = BATTERIES_PAGE.read_text(encoding="utf-8")
    assert "does not check the object at run time" not in text
    assert "fails with Python's own `AttributeError`" not in text

    protocol_paragraph = next(
        paragraph
        for paragraph in text.split("\n\n")
        if "RespClient" in paragraph and "MemcachedClient" in paragraph
    )
    assert "`CacheError`" in protocol_paragraph
    assert "missing" in protocol_paragraph.lower() or (
        "lacks" in protocol_paragraph.lower()
    )


def test_batteries_cache_page_documents_protocol_methods_and_create_key():
    text = BATTERIES_PAGE.read_text(encoding="utf-8")
    for name in (
        "get_connection_kwargs",
        "mget",
        "get",
        "set",
        "pexpire",
        "aclose",
        "multi_get",
        "add",
        "touch",
        "close",
        "create_key",
    ):
        assert (
            f"`{name}`" in text or f".{name}(" in text or f"`{name}(" in text
        ), name


def test_cache_pages_document_clear_cache_raising_for_all_backends():
    batteries_text = BATTERIES_PAGE.read_text(encoding="utf-8")
    assert "and so is a clearing that fails" not in batteries_text
    limits_section = batteries_text[batteries_text.index("## Limits") :]
    assert "`clear_cache()`" in limits_section
    assert "`CacheBackendError`" in limits_section

    odm_text = ODM_PAGE.read_text(encoding="utf-8")
    assert "When a cache backend of your own fails" not in odm_text
    not_seen_section = odm_text[
        odm_text.index("## What the cache does not see") : odm_text.index(
            "## Use the cache right"
        )
    ]
    assert "`clear_cache()`" in not_seen_section
    assert "`CacheBackendError`" in not_seen_section
