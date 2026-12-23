"""Document id URL encoding, jump/DBRef links, inside paths, and list resilience for mismatched _id types."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx2
import pytest
from bson import Binary, DBRef, Decimal128, ObjectId
from gridfs.asynchronous import AsyncGridFSBucket
from pydantic import ConfigDict, Field
from pymongo import AsyncMongoClient, monitoring
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PathError
from beanie.fields import FileRule, StoredFile
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._browse import (
    MAX_INSIDE_PATH,
    crumbs,
    dig,
    encode_path_segment,
    join_path,
    parse_query,
    split_path,
)
from beanie.platform.admin._common import (
    decode_doc_id,
    encode_doc_id,
    matches_declared_id_type,
)
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.introspection._ir import AnyType, Scalar
from tests.support.admin import KEY, SERVER_SECRET, open_admin_client
from tests.support.database import (
    dsn_with_database,
    init_on,
    unique_database_name,
)
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class SlugNote(Document):
    id: str = Field(default="")
    body: str
    meta: dict[str, Any] = Field(default_factory=dict)

    class Settings:
        name = "slug_notes"


class CatalogItem(Document):
    title: str

    class Settings:
        name = "catalog_items"


class NumberedItem(Document):
    id: int = Field(default=0)
    title: str

    class Settings:
        name = "numbered_items"


class CustomerProfile(Document):
    id: UUID = Field(default_factory=uuid4)
    label: str

    class Settings:
        name = "customer_profiles"


class InvoiceRecord(Document):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    note: Any = None
    customer: Any = None
    top_dot: dict[str, Any] | None = Field(default=None, alias="top.dot")
    price: Any = None
    tiny: Any = None
    ratio: float | None = None
    normal: Any = None

    class Settings:
        name = "invoice_records"


class SlashAttachment(Document):
    id: str = Field(default="")
    scan: Annotated[StoredFile, FileRule(max_size=1000)] = StoredFile()

    class Settings:
        name = "slash_attachments"


MODELS: tuple[type[Document], ...] = (
    SlugNote,
    CatalogItem,
    NumberedItem,
    CustomerProfile,
    InvoiceRecord,
    SlashAttachment,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _row_block(page_html: str, doc_id: str, *, table: bool) -> str:
    escaped = html.escape(doc_id, quote=True)
    tag = "tr" if table else "article"
    pattern = rf'<{tag}\b[^>]*data-id="{re.escape(escaped)}"[^>]*>.*?</{tag}>'
    match = re.search(pattern, page_html, re.DOTALL)
    assert match is not None, f"Row for {doc_id!r} not found in HTML"
    return match.group(0)


def _row_block_containing(page_html: str, needle: str, *, table: bool) -> str:
    tag = "tr" if table else "article"
    for match in re.finditer(
        rf"<{tag}\b[^>]*>.*?</{tag}>", page_html, re.DOTALL
    ):
        block = match.group(0)
        if needle in block:
            return block
    raise AssertionError(f"No <{tag}> containing {needle!r} found in HTML")


def _link_by_label(fragment: str, label: str) -> str:
    pattern = rf'<a\b[^>]*href="([^"]+)"[^>]*>\s*{re.escape(label)}\s*</a>'
    match = re.search(pattern, fragment)
    assert match is not None, f"Link {label!r} not found in {fragment[:300]!r}"
    return html.unescape(match.group(1))


def _id_cell_link(table_row: str) -> str:
    match = re.search(
        r'<a\b[^>]*class="(?:id-link )?mono"[^>]*href="([^"]+)"', table_row
    )
    assert match is not None, (
        f"Table _id link not found in {table_row[:300]!r}"
    )
    return html.unescape(match.group(1))


async def test_slash_doc_id_all_links_and_document_page_never_hit_another_document(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await SlugNote(id="victim", body="REAL-VICTIM").insert()
    await SlugNote(
        id="victim/delete",
        body="PLANTED-DELETE",
        meta={"tag": "NESTED-DELETE-VAL"},
    ).insert()
    await SlugNote(id="victim/in", body="PLANTED-IN").insert()
    await SlugNote(id="victim/peek", body="PLANTED-PEEK").insert()
    await SlugNote(id="plain", body="PLAIN-ROW").insert()

    client = await make_client()

    for query, is_table in (("", False), ("?view=table", True)):
        listing = await client.get(f"/c/slug_notes{query}")
        assert listing.status_code == 200

        plain_block = _row_block(listing.text, "plain", table=is_table)
        plain_open = _link_by_label(plain_block, "Open")
        assert plain_open == "/c/slug_notes/d/plain"
        plain_page = await client.get(plain_open)
        assert plain_page.status_code == 200
        assert "PLAIN-ROW" in plain_page.text

        for slug, expected_body in (
            ("victim/delete", "PLANTED-DELETE"),
            ("victim/in", "PLANTED-IN"),
            ("victim/peek", "PLANTED-PEEK"),
        ):
            block = _row_block(listing.text, slug, table=is_table)
            open_href = _link_by_label(block, "Open")
            opened = await client.get(open_href)
            assert opened.status_code == 200, (
                slug,
                open_href,
                opened.text[:300],
            )
            assert expected_body in opened.text, (
                slug,
                open_href,
                opened.text[:300],
            )
            assert "REAL-VICTIM" not in opened.text
            assert "Delete 1 document" not in opened.text

            if is_table:
                id_href = _id_cell_link(block)
                id_opened = await client.get(id_href)
                assert id_opened.status_code == 200, (slug, id_href)
                assert expected_body in id_opened.text
                assert "REAL-VICTIM" not in id_opened.text
                assert "Delete 1 document" not in id_opened.text

            dup_href = _link_by_label(block, "Duplicate")
            dup_page = await client.get(dup_href)
            assert dup_page.status_code == 200, (
                slug,
                dup_href,
                dup_page.text[:300],
            )
            assert expected_body in dup_page.text
            assert "REAL-VICTIM" not in dup_page.text

        planted_block = _row_block(
            listing.text, "victim/delete", table=is_table
        )
        delete_href = _link_by_label(planted_block, "Delete")
        confirm = await client.get(delete_href)
        assert confirm.status_code == 200, (delete_href, confirm.text[:300])
        assert "Delete 1 document" in confirm.text
        assert "PLANTED-DELETE" in confirm.text
        assert "REAL-VICTIM" not in confirm.text

        # Document page internal links (Delete, Duplicate, Inside)
        doc_page = await client.get(_link_by_label(planted_block, "Open"))
        assert doc_page.status_code == 200
        doc_delete = _link_by_label(doc_page.text, "Delete")
        doc_confirm = await client.get(doc_delete)
        assert doc_confirm.status_code == 200
        assert "Delete 1 document" in doc_confirm.text
        assert "PLANTED-DELETE" in doc_confirm.text
        assert "REAL-VICTIM" not in doc_confirm.text

        doc_dup = _link_by_label(doc_page.text, "Duplicate")
        doc_dup_page = await client.get(doc_dup)
        assert doc_dup_page.status_code == 200
        assert "PLANTED-DELETE" in doc_dup_page.text
        assert "REAL-VICTIM" not in doc_dup_page.text

        inside_matches = re.findall(
            r'href="(/c/slug_notes/d/[^"]+/in\?path=meta)"', doc_page.text
        )
        assert inside_matches, doc_page.text[:400]
        inside_page = await client.get(html.unescape(inside_matches[0]))
        assert inside_page.status_code == 200
        assert "NESTED-DELETE-VAL" in inside_page.text
        assert "REAL-VICTIM" not in inside_page.text

        # Delete via POST from both list and table views, then restore for second pass
        deleted = await client.post(delete_href, data={}, headers=TOKEN)
        assert deleted.status_code in (200, 303), deleted.text[:300]
        assert (
            await scratch_db["slug_notes"].find_one({"_id": "victim"})
            is not None
        )
        assert (
            await scratch_db["slug_notes"].find_one({"_id": "victim/delete"})
            is None
        )
        if not is_table:
            await SlugNote(
                id="victim/delete",
                body="PLANTED-DELETE",
                meta={"tag": "NESTED-DELETE-VAL"},
            ).insert()


async def test_dot_query_hash_percent_and_empty_doc_ids_round_trip_through_links(
    make_client: Callable[..., Any],
) -> None:
    cases = [
        ("..", "DOUBLE-DOT-BODY"),
        (".", "SINGLE-DOT-BODY"),
        ("x?view=json", "QUERY-ID-BODY"),
        ("a#frag", "HASH-ID-BODY"),
        ("a%2Fb", "PERCENT-ID-BODY"),
        ("a/b", "SLASH-ID-BODY"),
        ("", "EMPTY-ID-BODY"),
    ]
    for doc_id, body in cases:
        await SlugNote(id=doc_id, body=body).insert()

    client = await make_client()
    for query, is_table in (("", False), ("?view=table", True)):
        listing = await client.get(f"/c/slug_notes{query}")
        assert listing.status_code == 200

        for doc_id, body in cases:
            block = _row_block(listing.text, doc_id, table=is_table)
            open_href = _link_by_label(block, "Open")
            opened = await client.get(open_href)
            assert opened.status_code == 200, (
                query,
                doc_id,
                open_href,
                opened.text[:300],
            )
            assert body in opened.text, (
                query,
                doc_id,
                open_href,
                opened.text[:300],
            )
            for other_id, other_body in cases:
                if other_id != doc_id:
                    assert other_body not in opened.text

            dup_href = _link_by_label(block, "Duplicate")
            dup_page = await client.get(dup_href)
            assert dup_page.status_code == 200, (query, doc_id, dup_href)
            assert body in dup_page.text

            del_href = _link_by_label(block, "Delete")
            del_page = await client.get(del_href)
            assert del_page.status_code == 200, (query, doc_id, del_href)
            assert "Delete 1 document" in del_page.text
            assert body in del_page.text


async def test_dbref_to_slash_id_links_and_peek_target_document_in_all_views(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await SlugNote(id="victim", body="REAL-VICTIM").insert()
    await SlugNote(id="victim/delete", body="PLANTED-TARGET").insert()
    inserted = await scratch_db["invoice_records"].insert_one(
        {
            "note": DBRef("slug_notes", "victim/delete"),
            "refs": {"primary": DBRef("slug_notes", "victim/delete")},
        }
    )

    client = await make_client()
    for page_url in (
        "/c/invoice_records",
        "/c/invoice_records?view=table",
        f"/c/invoice_records/d/{inserted.inserted_id}",
        f"/c/invoice_records/d/{inserted.inserted_id}/in?path=refs",
    ):
        page = await client.get(page_url)
        assert page.status_code == 200, page_url
        matches = re.findall(r'href="(/c/slug_notes/d/[^"]+)"', page.text)
        assert matches, (page_url, page.text[:400])
        target_href = html.unescape(matches[0])
        opened = await client.get(target_href)
        assert opened.status_code == 200, (
            page_url,
            target_href,
            opened.text[:300],
        )
        assert "PLANTED-TARGET" in opened.text, (page_url, target_href)
        assert "REAL-VICTIM" not in opened.text
        assert "Delete 1 document" not in opened.text

    table_page = await client.get("/c/invoice_records?view=table")
    peek_matches = re.findall(
        r'data-peek="(/c/slug_notes/d/[^"]+/peek)"', table_page.text
    )
    assert peek_matches, table_page.text[:400]
    peek_page = await client.get(html.unescape(peek_matches[0]))
    assert peek_page.status_code == 200
    assert "PLANTED-TARGET" in peek_page.text
    assert "REAL-VICTIM" not in peek_page.text


async def test_jump_search_encodes_special_document_ids(
    make_client: Callable[..., Any],
) -> None:
    await SlugNote(id="victim", body="REAL-VICTIM").insert()
    cases = [
        ("victim/delete", "JUMP-SLASH-BODY"),
        ("x?view=json", "JUMP-QUERY-BODY"),
        ("..", "JUMP-DOTS-BODY"),
        ("a#frag", "JUMP-HASH-BODY"),
        ("a%2Fb", "JUMP-PERCENT-BODY"),
    ]
    for doc_id, body in cases:
        await SlugNote(id=doc_id, body=body).insert()

    client = await make_client()
    for doc_id, expected_body in cases:
        jump = await client.get(f"/jump?go={quote(doc_id, safe='')}")
        assert jump.status_code == 303, (doc_id, jump.status_code)
        location = jump.headers["location"]
        opened = await client.get(location)
        assert opened.status_code == 200, (doc_id, location, opened.text[:300])
        assert expected_body in opened.text, (doc_id, location)
        assert "REAL-VICTIM" not in opened.text
        assert "Delete 1 document" not in opened.text


async def test_table_and_inside_views_link_and_peek_uuid_dbref_by_uuid_text(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    customer = CustomerProfile(label="Ada Lovelace")
    await customer.insert()
    uuid_bin = Binary.from_uuid(customer.id)
    inserted = await scratch_db["invoice_records"].insert_one(
        {
            "customer": DBRef("customer_profiles", uuid_bin),
            "refs": {"primary": DBRef("customer_profiles", uuid_bin)},
        }
    )

    client = await make_client()
    expected_href = f"/c/customer_profiles/d/{customer.id}"
    expected_peek = f"{expected_href}/peek"

    table_page = await client.get("/c/invoice_records?view=table")
    assert table_page.status_code == 200
    assert "b%27" not in table_page.text
    assert expected_href in table_page.text
    assert f'data-peek="{expected_peek}"' in table_page.text

    peek_page = await client.get(expected_peek)
    assert peek_page.status_code == 200
    assert "Ada Lovelace" in peek_page.text

    inside_page = await client.get(
        f"/c/invoice_records/d/{inserted.inserted_id}/in?path=refs"
    )
    assert inside_page.status_code == 200
    assert "b%27" not in inside_page.text
    assert expected_href in inside_page.text

    target = await client.get(expected_href)
    assert target.status_code == 200
    assert "Ada Lovelace" in target.text


async def test_undeclared_id_with_long_string_does_not_blank_editor_list(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    long_normal_title = "LONG-NORMAL-" + ("N" * 3000)
    await CatalogItem(title="ALPHA-NORMAL").insert()
    await CatalogItem(title="BETA-NORMAL").insert()
    long_normal = CatalogItem(title=long_normal_title)
    await long_normal.insert()
    await scratch_db["catalog_items"].insert_one(
        {"_id": "junk-id", "title": "LONG-JUNK-" + ("L" * 3000)}
    )

    client = await make_client()
    for url, is_table in (
        ("/c/catalog_items", False),
        ("/c/catalog_items?view=table", True),
    ):
        page = await client.get(url)
        assert page.status_code == 200
        assert "is not a valid ObjectId" not in page.text
        assert "ALPHA-NORMAL" in page.text
        assert "BETA-NORMAL" in page.text
        assert "LONG-NORMAL-" in page.text
        assert "junk-id" in page.text
        assert "LONG-JUNK-" in page.text

        # Normal long-string document receives the full 3000-char value in its inline editor
        normal_block = _row_block(
            page.text, str(long_normal.id), table=is_table
        )
        assert f'data-old="{long_normal_title}"' in normal_block
        assert "data-editable" in normal_block

        # Undeclared-type _id document is rendered safely without an inline editor
        junk_block = _row_block_containing(
            page.text, "LONG-JUNK-", table=is_table
        )
        assert "data-editable" not in junk_block

    normal_doc = await client.get(f"/c/catalog_items/d/{long_normal.id}")
    assert normal_doc.status_code == 200
    assert f'data-old="{long_normal_title}"' in normal_doc.text

    junk_doc = await client.get("/c/catalog_items/d/junk-id")
    assert junk_doc.status_code == 400
    assert "The document cannot be read" in junk_doc.text
    assert "not a valid ObjectId" in junk_doc.text


async def test_mismatched_type_twin_id_does_not_link_to_real_document(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    real_oid = CatalogItem(title="REAL-ITEM")
    await real_oid.insert()
    real_text = str(real_oid.id)
    await scratch_db["catalog_items"].insert_one(
        {"_id": real_text, "title": "PLANTED-TWIN"}
    )

    real_int = NumberedItem(id=42, title="REAL-INT")
    await real_int.insert()
    await scratch_db["numbered_items"].insert_one(
        {"_id": "42", "title": "PLANTED-STR-42"}
    )

    client = await make_client()
    for collection, real_id_text, real_title, planted_title in (
        ("catalog_items", real_text, "REAL-ITEM", "PLANTED-TWIN"),
        ("numbered_items", "42", "REAL-INT", "PLANTED-STR-42"),
    ):
        for suffix, is_table in (("", False), ("?view=table", True)):
            page = await client.get(f"/c/{collection}{suffix}")
            assert page.status_code == 200
            assert real_title in page.text
            assert planted_title in page.text

            real_block = _row_block_containing(
                page.text, real_title, table=is_table
            )
            assert f"/c/{collection}/d/{real_id_text}" in real_block
            assert f'name="id" value="{real_id_text}"' in real_block

            planted_block = _row_block_containing(
                page.text, planted_title, table=is_table
            )
            assert f"/c/{collection}/d/{real_id_text}" not in planted_block
            assert f"copy={real_id_text}" not in planted_block
            assert 'name="id"' not in planted_block
            assert f'data-id="{real_id_text}"' not in planted_block
            assert "data-editable" not in planted_block


async def test_inside_view_opens_dotted_keys_deep_paths_and_rejects_leading_zero_index(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    long_key = "k" * 320
    inserted = await scratch_db["invoice_records"].insert_one(
        {
            "top.dot": {"inner": "TOP-DOTTED-VAL"},
            "box": {
                "in.ner": {"sub.key": {"leaf": "FOUND-DOTTED"}},
                "in": {"ner": {"leaf": "NESTED-PLAIN-PATH"}},
            },
            "items": ["zero", "one", "two"],
            "entries": [{"sub.name": {"leaf": "LIST-DICT-DOTTED"}}],
            long_key: {"leaf": "DEEP-320-VAL"},
        }
    )
    doc_id = inserted.inserted_id
    client = await make_client()

    # Top-level dotted key from document page and table view
    for source_url in (
        f"/c/invoice_records/d/{doc_id}",
        "/c/invoice_records?view=table",
    ):
        source = await client.get(source_url)
        assert source.status_code == 200
        top_links = [
            html.unescape(href)
            for href in re.findall(
                rf'href="(/c/invoice_records/d/{re.escape(str(doc_id))}/in\?path=[^"]+)"',
                source.text,
            )
            if "top" in href
        ]
        assert top_links, (source_url, source.text[:400])
        top_page = await client.get(top_links[0])
        assert top_page.status_code == 200, (source_url, top_links[0])
        assert "TOP-DOTTED-VAL" in top_page.text

    # Dotted key 'in.ner' vs nested 'in' -> 'ner' collision + multi-level breadcrumbs
    box_page = await client.get(f"/c/invoice_records/d/{doc_id}/in?path=box")
    assert box_page.status_code == 200
    drill_links = [
        html.unescape(href)
        for href in re.findall(
            rf'href="(/c/invoice_records/d/{re.escape(str(doc_id))}/in\?path=[^"]+)"',
            box_page.text,
        )
        if not href.endswith("path=box")
    ]
    assert len(drill_links) >= 2, drill_links

    dotted_link = next(u for u in drill_links if "ner" in u)
    dotted_page = await client.get(dotted_link)
    assert dotted_page.status_code == 200, (
        dotted_link,
        dotted_page.text[:300],
    )
    assert "sub.key" in dotted_page.text
    assert "NESTED-PLAIN-PATH" not in dotted_page.text

    sub_links = [
        html.unescape(href)
        for href in re.findall(
            rf'href="(/c/invoice_records/d/{re.escape(str(doc_id))}/in\?path=[^"]+)"',
            dotted_page.text,
        )
        if "sub" in href
    ]
    assert sub_links, dotted_page.text[:400]
    leaf_page = await client.get(sub_links[0])
    assert leaf_page.status_code == 200, (sub_links[0], leaf_page.text[:300])
    assert "FOUND-DOTTED" in leaf_page.text
    assert "NESTED-PLAIN-PATH" not in leaf_page.text

    # Breadcrumb for 'in.ner' on the leaf page navigates back to 'in.ner'
    crumb_href = _link_by_label(leaf_page.text, "in.ner")
    crumb_page = await client.get(crumb_href)
    assert crumb_page.status_code == 200, crumb_href
    assert "sub.key" in crumb_page.text

    # Plain nested path 'box.in.ner' still opens NESTED-PLAIN-PATH
    plain_nested = await client.get(
        f"/c/invoice_records/d/{doc_id}/in?path=box.in.ner"
    )
    assert plain_nested.status_code == 200
    assert "NESTED-PLAIN-PATH" in plain_nested.text
    assert "FOUND-DOTTED" not in plain_nested.text

    # Path longer than 300 characters is not truncated to a wrong path
    doc_page = await client.get(f"/c/invoice_records/d/{doc_id}")
    long_links = [
        html.unescape(href)
        for href in re.findall(
            rf'href="(/c/invoice_records/d/{re.escape(str(doc_id))}/in\?path=[^"]+)"',
            doc_page.text,
        )
        if "kkkkkkkkkk" in href
    ]
    assert long_links, doc_page.text[:400]
    long_page = await client.get(long_links[0])
    assert long_page.status_code == 200, (long_links[0], long_page.text[:300])
    assert "DEEP-320-VAL" in long_page.text

    # List of objects with a dotted key (InsideView.mapping_rows)
    entries_page = await client.get(
        f"/c/invoice_records/d/{doc_id}/in?path=entries"
    )
    assert entries_page.status_code == 200
    entry_links = [
        html.unescape(href)
        for href in re.findall(
            rf'href="(/c/invoice_records/d/{re.escape(str(doc_id))}/in\?path=[^"]+)"',
            entries_page.text,
        )
        if "sub" in href
    ]
    assert entry_links, entries_page.text[:400]
    entry_leaf = await client.get(entry_links[0])
    assert entry_leaf.status_code == 200, (
        entry_links[0],
        entry_leaf.text[:300],
    )
    assert "LIST-DICT-DOTTED" in entry_leaf.text

    # Canonical array indices work; leading-zero indices fail with PathError heading and hint
    zero_index = await client.get(
        f"/c/invoice_records/d/{doc_id}/in?path=items.0"
    )
    assert zero_index.status_code == 200
    assert "zero" in zero_index.text

    one_index = await client.get(
        f"/c/invoice_records/d/{doc_id}/in?path=items.1"
    )
    assert one_index.status_code == 200
    assert "one" in one_index.text

    for bad_index in ("00", "01"):
        bad = await client.get(
            f"/c/invoice_records/d/{doc_id}/in?path=items.{bad_index}"
        )
        assert bad.status_code == 404, (bad_index, bad.status_code)
        assert "There is nothing at this path" in bad.text
        assert bad_index in bad.text
        assert "Use " in bad.text


async def test_only_undeclared_id_long_string_renders_without_refetch(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["catalog_items"].insert_one(
        {"_id": "only-junk", "title": "ONLY-JUNK-" + ("J" * 3000)}
    )
    client = await make_client()
    for url, is_table in (
        ("/c/catalog_items", False),
        ("/c/catalog_items?view=table", True),
    ):
        page = await client.get(url)
        assert page.status_code == 200
        assert "ONLY-JUNK-" in page.text
        block = _row_block_containing(page.text, "ONLY-JUNK-", table=is_table)
        assert "data-editable" not in block


def test_doc_id_and_inside_path_codecs_and_type_matching() -> None:
    from urllib.parse import unquote

    for raw in (
        "",
        "~",
        ".",
        "..",
        "plain",
        "victim/delete",
        "a%2Fb",
        "a?b#c",
    ):
        encoded = encode_doc_id(raw)
        assert "/" not in encoded
        assert decode_doc_id(unquote(encoded)) == raw

    assert matches_declared_id_type("anything", ()) is True
    assert matches_declared_id_type("anything", (AnyType(),)) is True
    assert matches_declared_id_type(42, (Scalar("int"),)) is True
    assert matches_declared_id_type(True, (Scalar("int"),)) is False
    assert matches_declared_id_type(b"raw", (Scalar("binData"),)) is True
    assert matches_declared_id_type("raw", (Scalar("binData"),)) is False
    uid = uuid4()
    assert matches_declared_id_type(uid, (Scalar("binData", 4),)) is True
    assert (
        matches_declared_id_type(
            Binary.from_uuid(uid), (Scalar("binData", 4),)
        )
        is True
    )
    assert matches_declared_id_type("nope", (Scalar("binData", 4),)) is False
    assert matches_declared_id_type("x", (Scalar("regex"),)) is True

    parts = ["box", "in.ner", "a~b", "c~1d"]
    joined = join_path(parts)
    assert split_path(joined) == parts
    assert [c.label for c in crumbs(joined)] == parts
    assert encode_path_segment("a.b~c") == "a~1b~0c"

    with pytest.raises(PathError, match="too long"):
        dig({"a": 1}, "a" * (MAX_INSIDE_PATH + 1))


async def test_slash_doc_id_stored_file_download_and_plain_new_form(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    bucket = AsyncGridFSBucket(
        scratch_db, bucket_name="slash_attachments_files"
    )
    file_id = await bucket.upload_from_stream("note.txt", b"slash-file-bytes")
    await scratch_db["slash_attachments"].insert_one(
        {
            "_id": "victim/file",
            "scan": {
                "id": file_id,
                "filename": "note.txt",
                "content_type": "text/plain",
                "size": 16,
            },
        }
    )

    client = await make_client()
    listing = await client.get("/c/slash_attachments")
    assert listing.status_code == 200
    block = _row_block(listing.text, "victim/file", table=False)
    doc_page = await client.get(_link_by_label(block, "Open"))
    assert doc_page.status_code == 200
    file_links = re.findall(
        r'href="(/c/slash_attachments/d/[^"]+/file\?path=scan)"',
        doc_page.text,
    )
    assert file_links, doc_page.text[:400]
    downloaded = await client.get(html.unescape(file_links[0]))
    assert downloaded.status_code == 200
    assert downloaded.content == b"slash-file-bytes"

    new_form = await client.get("/c/slug_notes/new")
    assert new_form.status_code == 200


async def test_reachable_oversized_document_adds_too_large_note_without_editor(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    oversized = CatalogItem(title="HUGE-" + ("H" * 300_000))
    await oversized.insert()

    client = await make_client()
    page = await client.get("/c/catalog_items")
    assert page.status_code == 200
    assert "larger than the response limit" in html.unescape(page.text)
    block = _row_block(page.text, str(oversized.id), table=False)
    assert "data-editable" not in block


class _CommandCounter(monitoring.CommandListener):
    def __init__(self) -> None:
        self.finds: list[str] = []
        self.distincts: list[str] = []
        self.aggregates: list[str] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "find":
            self.finds.append(str(event.command.get("find", "")))
        elif event.command_name == "distinct":
            self.distincts.append(str(event.command.get("distinct", "")))
        elif event.command_name == "aggregate":
            self.aggregates.append(str(event.command.get("aggregate", "")))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


class CatalogItemFilterAdmin(ModelAdmin):
    list_filter = ("title",)


async def test_inside_path_rejects_excessive_chars_and_steps_with_400_and_hint() -> (
    None
):
    db_name = unique_database_name("admin_inside_bounds")
    counter = _CommandCounter()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name),
        event_listeners=[counter],
    )
    try:
        db = mongo[db_name]
        await init_on(db, *MODELS, skip_indexes=True)
        inserted = await db["invoice_records"].insert_one(
            {"note": {"child": "ok"}, "tags": ["first"]}
        )
        doc_id = str(inserted.inserted_id)

        too_long = "a" * (MAX_INSIDE_PATH + 1)
        dot_only_over = "." * (MAX_INSIDE_PATH + 1)
        too_many_steps = ".".join(["a"] * 101)
        assert len(too_many_steps) < MAX_INSIDE_PATH

        async with open_admin_client(db, models=MODELS) as client:
            for bad_path in (too_long, dot_only_over, too_many_steps):
                counter.finds.clear()
                reply = await client.get(
                    f"/c/invoice_records/d/{doc_id}/in",
                    params={"path": bad_path},
                )
                assert reply.status_code == 400, (
                    len(bad_path),
                    reply.status_code,
                )
                assert len(reply.text) < 20_000
                assert "Use a shorter path inside the document." in reply.text
                assert (
                    "too long" in reply.text.lower()
                    or "too many steps" in reply.text.lower()
                )
                assert "invoice_records" not in counter.finds

            ok = await client.get(
                f"/c/invoice_records/d/{doc_id}/in",
                params={"path": "note.child"},
            )
            assert ok.status_code == 200
            assert "ok" in ok.text

            missing = await client.get(
                f"/c/invoice_records/d/{doc_id}/in",
                params={"path": "missing.key"},
            )
            assert missing.status_code == 404

        for bad_path in (too_long, dot_only_over, too_many_steps):
            with pytest.raises(PathError) as dig_err:
                dig({"a": 1}, bad_path)
            assert (
                dig_err.value.beanie_hint
                == "Use a shorter path inside the document."
            )
            assert (
                "too long" in str(dig_err.value).lower()
                or "too many steps" in str(dig_err.value).lower()
            )
            with pytest.raises(PathError) as crumb_err:
                crumbs(bad_path)
            assert (
                crumb_err.value.beanie_hint
                == "Use a shorter path inside the document."
            )

        exact_len_key = "k" * MAX_INSIDE_PATH
        assert dig({"a": 1}, "") == {"a": 1}
        assert crumbs("") == []
        assert dig({exact_len_key: "hit"}, exact_len_key) == "hit"
        assert len(crumbs(exact_len_key)) == 1
        nested_steps = ".".join(["n"] * 20)
        assert len(crumbs(nested_steps)) == 20
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()


async def test_list_page_rejects_too_many_filter_conditions_with_400_and_hint() -> (
    None
):
    db_name = unique_database_name("admin_filter_bounds")
    counter = _CommandCounter()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name),
        event_listeners=[counter],
    )
    try:
        db = mongo[db_name]
        await init_on(db, *MODELS, skip_indexes=True)
        await CatalogItem(title="item-0").insert()

        too_many = [f"title|is|item-{i}" for i in range(21)]
        async with open_admin_client(db, models=MODELS) as client:
            counter.finds.clear()
            over = await client.get(
                "/c/catalog_items",
                params=[("f", cond) for cond in too_many],
            )
            assert over.status_code == 400
            assert len(over.text) < 20_000
            assert "at most 20 filter conditions" in over.text.lower()
            assert "Remove some filter conditions and try again." in over.text
            assert "catalog_items" not in counter.finds

            at_limit = await client.get(
                "/c/catalog_items",
                params=[("f", cond) for cond in too_many[:20]],
            )
            assert at_limit.status_code == 200

        _, _, _, error = parse_query(None, too_many, None, None)
        assert error is not None
        assert "at most 20 filter conditions" in error.lower()
        assert "Remove some filter conditions and try again." in error
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()


async def test_document_page_batches_reference_labels_without_n_plus_one_finds() -> (
    None
):
    db_name = unique_database_name("admin_ref_batch")
    counter = _CommandCounter()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name),
        event_listeners=[counter],
    )
    try:
        db = mongo[db_name]
        await init_on(db, *MODELS, skip_indexes=True)
        items = [CatalogItem(title=f"Item-{i}") for i in range(25)]
        for item in items:
            await item.insert()
        dangling_id = ObjectId()
        unlabeled = await db["catalog_items"].insert_one({})
        inserted = await db["invoice_records"].insert_one(
            {
                "note": "batch-test",
                "catalog_item_id": items[0].id,
                "refs": [
                    *(DBRef("catalog_items", item.id) for item in items),
                    DBRef("catalog_items", items[0].id),
                    DBRef("catalog_items", dangling_id),
                    DBRef("catalog_items", unlabeled.inserted_id),
                ],
            }
        )
        async with open_admin_client(db, models=MODELS) as client:
            counter.finds.clear()
            page = await client.get(
                f"/c/invoice_records/d/{inserted.inserted_id}"
            )
            assert page.status_code == 200
            assert "Item-0" in page.text
            assert "Item-24" in page.text
            catalog_finds = counter.finds.count("catalog_items")
            assert catalog_finds <= 2, catalog_finds
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()


async def test_document_page_skips_reference_label_when_target_collection_is_unreadable(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    secret_item = CatalogItem(title="SecretCatalogLabel")
    await secret_item.insert()
    invoice = await scratch_db["invoice_records"].insert_one(
        {
            "note": "visible-invoice",
            "refs": [DBRef("catalog_items", secret_item.id)],
        }
    )

    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_role(
        AccessRole(
            name="invoice_viewer",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("invoice_records"),),
            rights={Right.READ},
        )
    )
    password = "a long password"
    await accounts.create_user("viewer", ["invoice_viewer"], password=password)
    cfg = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    async with (
        open_admin_client(
            scratch_db, config=cfg, models=MODELS, signed_in=False
        ) as app_client,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app_client.app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        ) as viewer,
    ):
        signed = await viewer.post(
            "/login",
            data={"username": "viewer", "password": password},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert signed.status_code == 303
        page = await viewer.get(f"/c/invoice_records/d/{invoice.inserted_id}")
        assert page.status_code == 200
        assert "visible-invoice" in page.text
        assert "SecretCatalogLabel" not in page.text


async def test_list_filter_uses_bounded_aggregation_instead_of_unfiltered_distinct() -> (
    None
):
    db_name = unique_database_name("admin_list_filter_bound")
    counter = _CommandCounter()
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name),
        event_listeners=[counter],
    )
    try:
        db = mongo[db_name]
        await init_on(db, CatalogItem, skip_indexes=True)
        docs = [{"title": "popular"} for _ in range(10)] + [
            {"title": f"unique-{i}"} for i in range(50)
        ]
        await db["catalog_items"].insert_many(docs)

        async with open_admin_client(
            db,
            models=[CatalogItem],
            registry={CatalogItem: CatalogItemFilterAdmin},
        ) as client:
            counter.distincts.clear()
            counter.aggregates.clear()
            page = await client.get("/c/catalog_items")
            assert page.status_code == 200
            assert "popular" in page.text
            assert counter.distincts.count("catalog_items") == 0, (
                counter.distincts
            )
            assert counter.aggregates.count("catalog_items") >= 1
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()


async def test_table_view_formats_extreme_numbers_compactly_without_span_amplification(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["invoice_records"].insert_one(
        {
            "note": "extreme-nums",
            "price": Decimal128("1E+6144"),
            "tiny": Decimal128("1E-6143"),
            "ratio": 1e308,
            "normal": Decimal128("12345.67"),
        }
    )
    await scratch_db["invoice_records"].insert_one(
        {
            "note": "normal-float",
            "ratio": 12345.5,
        }
    )
    client = await make_client()
    table = await client.get(
        "/c/invoice_records?view=table&cols=price&cols=tiny&cols=ratio&cols=normal"
    )
    assert table.status_code == 200
    assert len(table.text) < 40_000
    assert table.text.count('<span class="dg">') < 20
    lowered = table.text.lower()
    assert "e+6144" in lowered
    assert "e-6143" in lowered
    assert "1e+308" in lowered
    assert (
        '<span class="dg">12</span><span class="dg">345</span>.67'
        in table.text
    )
    assert (
        '<span class="dg">12</span><span class="dg">345</span>.5' in table.text
    )
