"""Feature tests for packaged static assets, vendored script integrity, path safety, and file downloads."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

import pytest
from bson import ObjectId
from gridfs.asynchronous import AsyncGridFSBucket
from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import FileRule, StoredFile
from beanie.platform.admin._stored_files import file_at, send_file
from tests.support.admin import AdminClient
from tests.support.database import init_on
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


class Note(BaseModel):
    id: ObjectId
    text: str

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PeopleRow(Document):
    name: str
    cv: Annotated[StoredFile, FileRule(max_size=1000)] | None = None
    note: Note | None = None

    class Settings:
        name = "people"


MODELS: tuple[type[Document], ...] = (PeopleRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


HTMX_SHA256 = (
    "e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447"
)
PACKAGE = resources.files("beanie.platform.admin")
DOC_ID = ObjectId()
FILE_NAME = 'Résumé "cv".html'


# ----------------------------------------------------------- packaged assets


def test_templates_and_assets_ship_with_the_package() -> None:
    for name in (
        "templates/base.html",
        "templates/index.html",
        "static/admin.css",
        "static/admin.js",
        "static/inline.js",
        "static/theme.js",
        "static/htmx.min.js",
        "static/htmx.LICENSE",
        "static/beanie-icon.svg",
        "static/beanie-favicon.svg",
    ):
        assert (PACKAGE / name).is_file(), name
    assert not (PACKAGE / "static/beanie-logo.svg").is_file()


def test_the_vendored_script_is_the_reviewed_one_with_its_licence() -> None:
    script = (PACKAGE / "static/htmx.min.js").read_bytes()
    assert hashlib.sha256(script).hexdigest() == HTMX_SHA256
    licence = (PACKAGE / "static/htmx.LICENSE").read_text(encoding="utf-8")
    assert "Permission to use, copy, modify" in licence


def test_templates_have_no_inline_styles_or_handlers() -> None:
    for path in (PACKAGE / "templates").iterdir():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\sstyle\s*=", text), path.name
        assert not re.search(r"\son[a-z]+\s*=", text), path.name
        assert "javascript:" not in text, path.name


def _license_texts() -> set[Path]:
    record = json.loads(
        (REPOSITORY / "third_party" / "vendored.json").read_text(
            encoding="utf-8"
        )
    )
    root = Path(str(PACKAGE)).resolve()
    texts: set[Path] = set()
    for entry in record["files"]:
        if entry["kind"] == "license-text":
            path = (REPOSITORY / entry["path"]).resolve()
            if root in path.parents:
                texts.add(path)
    return texts


def test_assets_load_nothing_from_other_sites() -> None:
    licenses = _license_texts()
    assert licenses
    for folder in ("templates", "static"):
        for path in (PACKAGE / folder).rglob("*"):
            if not path.is_file() or path.suffix == ".woff2":
                continue
            if path.name in (
                "htmx.min.js",
                "beanie-icon.svg",
                "beanie-favicon.svg",
            ):
                continue
            if Path(str(path)).resolve() in licenses:
                continue
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"https?://", text), path.name


async def test_served_pages_point_only_at_the_panel(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client()
    html = (await client.get("/")).text
    urls = re.findall(r'(?:src|href)="([^"]*)"', html)
    assert urls
    assert all(url.startswith(("/", "#")) for url in urls), urls
    assert (
        '<link rel="icon" href="/static/beanie-favicon.svg" '
        'type="image/svg+xml">'
    ) in html
    assert '<img src="/static/beanie-icon.svg"' in html
    assert "beanie-logo.svg" not in html


@pytest.mark.parametrize(
    "path, kind",
    [
        ("/static/admin.css", "text/css"),
        ("/static/admin.js", "javascript"),
        ("/static/htmx.min.js", "javascript"),
        ("/static/beanie-icon.svg", "image/svg+xml"),
        ("/static/beanie-favicon.svg", "image/svg+xml"),
    ],
)
async def test_assets_are_served(
    make_client: Callable[..., Any], path: str, kind: str
) -> None:
    client = await make_client()
    response = await client.get(path)
    assert response.status_code == 200
    assert kind in response.headers["content-type"]


@pytest.mark.parametrize(
    "path",
    [
        "/static/%2e%2e/app.py",
        "/static/..%2fapp.py",
        "/static/%2e%2e%2f%2e%2e%2fsecurity.py",
        "/static/....//app.py",
        "/static/%252e%252e/app.py",
        "/static//etc/passwd",
        "/static/templates/base.html",
        "/static/",
    ],
)
async def test_the_static_route_cannot_read_other_files(
    make_client: Callable[..., Any], path: str
) -> None:
    client = await make_client()
    response = await client.get(path)
    assert response.status_code in (400, 404)
    assert "def " not in response.text


# ---------------------------------------------------- stored file downloads


@pytest.fixture
async def stored(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    bucket = AsyncGridFSBucket(scratch_db, bucket_name="people_files")
    file_id = await bucket.upload_from_stream(FILE_NAME, b"<script>x</script>")
    await scratch_db["people"].insert_one(
        {
            "_id": DOC_ID,
            "name": "Ann",
            "cv": {
                "id": file_id,
                "filename": FILE_NAME,
                "content_type": "text/html",
                "size": 18,
            },
            "note": {"id": ObjectId(), "text": "not a file"},
        }
    )
    return await make_client()


async def test_the_document_page_links_a_stored_file(
    stored: AdminClient,
) -> None:
    html = (await stored.get(f"/c/people/d/{DOC_ID}")).text
    assert f"/c/people/d/{DOC_ID}/file?path=cv" in html
    assert "/file?path=note" not in html
    assert html.count("Download") == 1


async def test_the_file_is_sent_as_a_download_and_never_shown(
    stored: AdminClient,
) -> None:
    response = await stored.get(f"/c/people/d/{DOC_ID}/file?path=cv")
    assert response.status_code == 200
    assert response.content == b"<script>x</script>"
    assert response.headers["content-type"].startswith(
        "application/octet-stream"
    )
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''" in disposition
    assert '"cv"' not in disposition
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", ["note", "name", "missing", "cv.id", ""])
async def test_only_a_stored_file_can_be_downloaded(
    stored: AdminClient, path: str
) -> None:
    response = await stored.get(f"/c/people/d/{DOC_ID}/file?path={path}")
    assert response.status_code == 404


async def test_there_is_no_download_without_the_key(
    make_client: Callable[..., Any], stored: AdminClient
) -> None:
    anonymous = await make_client(signed_in=False)
    response = await anonymous.get(f"/c/people/d/{DOC_ID}/file?path=cv")
    assert response.status_code == 401


async def test_a_document_that_does_not_exist_has_no_file(
    stored: AdminClient,
) -> None:
    response = await stored.get(f"/c/people/d/{ObjectId()}/file?path=cv")
    assert response.status_code == 404


def test_a_path_that_is_not_in_the_document_is_no_file() -> None:
    document = {"cv": {"id": ObjectId(), "filename": "a", "size": 1}}
    assert file_at(document, "cv") is not None
    assert file_at(document, "missing") is None
    assert file_at(document, "cv.id.x") is None
    assert file_at({"cv": "text"}, "cv") is None


async def test_a_file_that_is_not_in_the_bucket_is_a_404(
    stored: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    reply = await send_file(scratch_db, "people", ObjectId(), "gone.txt")
    assert reply.status_code == 404
    assert b"not in the database" in reply.body
