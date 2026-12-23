"""Feature tests for HTMX content-type safety, non-HTML download boost exclusion,
and escaped 422 HTML validation errors in the admin panel."""

from __future__ import annotations

import re
from collections.abc import Callable
from html.parser import HTMLParser
from importlib import resources
from typing import Annotated, Any

import pytest
from bson import ObjectId
from gridfs.asynchronous import AsyncGridFSBucket
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.fields import FileRule, StoredFile
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class LedgerRecord(Document):
    title: str

    class Settings:
        name = "ledger_records"


class AttachmentRecord(Document):
    label: str
    scan: Annotated[StoredFile, FileRule(max_size=100_000)] = StoredFile()

    class Settings:
        name = "attachment_records"


MODELS: tuple[type[Document], ...] = (
    LedgerRecord,
    AttachmentRecord,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


class AnchorCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[dict[str, str | None]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "a":
            self.anchors.append(dict(attrs))


def _anchors(html: str) -> list[dict[str, str | None]]:
    parser = AnchorCollector()
    parser.feed(html)
    return parser.anchors


def _extract_text(html: str, pattern: str) -> str:
    match = re.search(pattern, html, re.DOTALL)
    assert match is not None, f"missing {pattern!r} in response"
    return re.sub(r"<[^>]+>", "", match.group(1)).strip()


async def test_export_menu_links_disable_htmx_boost(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await scratch_db["ledger_records"].insert_one({"title": "alpha"})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get("/c/ledger_records")
    assert reply.status_code == 200
    export_links = [
        a for a in _anchors(reply.text) if "/export?" in (a.get("href") or "")
    ]
    assert len(export_links) >= 4
    for anchor in export_links:
        assert anchor.get("hx-boost") == "false", anchor


async def test_stored_file_download_link_disables_htmx_boost(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    bucket = AsyncGridFSBucket(
        scratch_db, bucket_name="attachment_records_files"
    )
    file_id = await bucket.upload_from_stream("report.bin", b"binary payload")
    doc_id = ObjectId()
    await scratch_db["attachment_records"].insert_one(
        {
            "_id": doc_id,
            "label": "scan-doc",
            "scan": {
                "id": file_id,
                "filename": "report.bin",
                "size": 14,
            },
        }
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get(f"/c/attachment_records/d/{doc_id}")
    assert reply.status_code == 200
    download_links = [
        a
        for a in _anchors(reply.text)
        if "download" in a or "/file?" in (a.get("href") or "")
    ]
    assert download_links
    for anchor in download_links:
        assert anchor.get("hx-boost") == "false", anchor


def test_all_templates_disable_htmx_boost_on_download_and_export_links() -> (
    None
):
    templates = resources.files("beanie.platform.admin") / "templates"
    anchor_re = re.compile(r"<a\b[^>]*>", re.IGNORECASE)
    offenders: list[str] = []
    for path in templates.iterdir():
        if not path.name.endswith(".html"):
            continue
        text = path.read_text(encoding="utf-8")
        for match in anchor_re.finditer(text):
            tag = match.group(0)
            is_non_html = (
                "export_url" in tag
                or "row.download" in tag
                or re.search(r"\bdownload\b", tag) is not None
            )
            if is_non_html and 'hx-boost="false"' not in tag:
                offenders.append(f"{path.name}: {tag}")
    assert offenders == []


@pytest.mark.parametrize(
    "query,param_name,forbidden",
    [
        ("page=<img src=x onerror=alert(1)>", "page", "<img src=x"),
        ("size=<script>alert(1)</script>", "size", "<script>alert(1)"),
        ("page=notanint", "page", '{"detail"'),
    ],
)
async def test_invalid_query_param_renders_escaped_html_error_422(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    query: str,
    param_name: str,
    forbidden: str,
) -> None:
    await scratch_db["ledger_records"].insert_one({"title": "alpha"})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get(f"/c/ledger_records?{query}")
    assert reply.status_code == 422
    assert reply.headers["content-type"].lower().startswith("text/html")
    assert "<!doctype html>" in reply.text.lower()
    assert forbidden not in reply.text
    heading = _extract_text(reply.text, r'<h1 class="page-title">(.*?)</h1>')
    assert heading
    message = _extract_text(
        reply.text,
        r'<div class="notice notice-danger" role="alert">\s*<span>(.*?)</span>',
    )
    assert message
    assert param_name in message


async def test_invalid_query_param_on_boosted_htmx_renders_full_error_page(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await scratch_db["ledger_records"].insert_one({"title": "alpha"})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get(
        "/c/ledger_records?page=<img src=x onerror=alert(1)>",
        headers={"HX-Request": "true", "HX-Boosted": "true"},
    )
    assert reply.status_code == 422
    assert reply.headers["content-type"].lower().startswith("text/html")
    assert "<!doctype html>" in reply.text.lower()
    assert "data-dialog-close" not in reply.text
    assert "<img src=x" not in reply.text
    assert "onerror=alert(1)" not in reply.text
    heading = _extract_text(reply.text, r'<h1 class="page-title">(.*?)</h1>')
    assert heading
    message = _extract_text(
        reply.text,
        r'<div class="notice notice-danger" role="alert">\s*<span>(.*?)</span>',
    )
    assert "page" in message


async def test_invalid_query_param_in_htmx_dialog_renders_dialog_error_fragment(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await scratch_db["ledger_records"].insert_one({"title": "alpha"})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )
    reply = await client.get(
        "/c/ledger_records?page=<img src=x onerror=alert(1)>",
        headers={"HX-Request": "true", "HX-Target": "admin-dialog-body"},
    )
    assert reply.status_code == 422
    assert reply.headers["content-type"].lower().startswith("text/html")
    assert "<!doctype html>" not in reply.text.lower()
    assert "<img" not in reply.text
    assert "data-dialog-close" in reply.text
    heading = _extract_text(
        reply.text,
        r'<h2 class="dialog-title" id="admin-dialog-title">(.*?)</h2>',
    )
    assert heading
    message = _extract_text(
        reply.text, r'<div class="notice notice-danger">(.*?)</div>'
    )
    assert "page" in message


async def test_stored_htmx_payload_export_returns_safe_download_headers(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    payload = '<div hx-post="/admin/users" hx-trigger="load">pwn</div>'
    await scratch_db["ledger_records"].insert_one({"title": payload})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL)
    )

    json_reply = await client.get("/c/ledger_records/export?format=json")
    assert json_reply.status_code == 200
    assert (
        json_reply.headers["content-type"]
        .lower()
        .startswith("application/json")
    )
    assert (
        json_reply.headers["content-disposition"]
        .lower()
        .startswith("attachment")
    )
    assert json_reply.headers["x-content-type-options"].lower() == "nosniff"

    csv_reply = await client.get("/c/ledger_records/export?format=csv")
    assert csv_reply.status_code == 200
    assert csv_reply.headers["content-type"].lower().startswith("text/csv")
    assert (
        csv_reply.headers["content-disposition"]
        .lower()
        .startswith("attachment")
    )
    assert csv_reply.headers["x-content-type-options"].lower() == "nosniff"


def test_validation_message_fallback_without_parameter_names() -> None:
    from fastapi.exceptions import RequestValidationError

    from beanie.platform.admin._guard import _validation_message

    assert (
        _validation_message(RequestValidationError([{"type": "value_error"}]))
        == "One or more request parameters are invalid."
    )
