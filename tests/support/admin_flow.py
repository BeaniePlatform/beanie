"""Page flows of the panel for scenario tests: add, edit and inline edit as a person does them (helpers only)."""

from __future__ import annotations

import html as html_lib
import re
from html.parser import HTMLParser
from typing import Any

import httpx2

from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    EMBEDDED_TOKEN,
    KEY,
    AdminClient,
    SessionClient,
    csrf_from_html,
)
from tests.support.servers import LOCALHOST

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


def token_of(client: AdminClient) -> dict[str, str]:
    """The CSRF header a client already carries (a signed-in server panel), else the one of the local key."""
    if isinstance(client, SessionClient):
        return EMBEDDED_TOKEN
    carried = client.headers.get("x-csrf-token")
    return {"X-CSRF-Token": carried} if carried else TOKEN


def notice_of(page: str) -> str:
    """The text of the notices of a rendered page (what a refusal says)."""
    found = re.findall(r'class="notice[^"]*"[^>]*>(.*?)</div>', page, re.S)
    return html_lib.unescape(" | ".join(found)) or page[-400:]


def shown_text(page: str) -> str:
    """A page without the whole values its editors hold: what a person reads."""
    return re.sub(r' data-(?:old|options)="[^"]*"', "", page)


async def add_document(
    client: AdminClient, collection: str, text: str
) -> httpx2.Response:
    """Save a new document typed as JSON text: the save response."""
    return await client.post(
        f"/c/{collection}/new/save",
        data={"mode": "json", "document": text},
        headers=token_of(client),
    )


async def copy_text(client: AdminClient, collection: str, doc_id: Any) -> str:
    """The JSON text the pre-filled form of a duplicate offers."""
    page = await client.get(f"/c/{collection}/new?copy={doc_id}")
    assert page.status_code == 200, page.text[:600]
    found = re.search(
        r'<textarea[^>]*name="document"[^>]*>(.*?)</textarea>', page.text, re.S
    )
    assert found, page.text[:600]
    return html_lib.unescape(found.group(1))


class _Editable(HTMLParser):
    """The fields a rendered document page offers for editing in place."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, str | None]] = {}

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        found = dict(attrs)
        if "data-field" in found and "data-editable" in found:
            self.fields[found["data-field"] or ""] = found


def editable_fields(page: str) -> dict[str, dict[str, str | None]]:
    """The fields of a document page that carry a pencil, by name, with their data-* attributes."""
    parser = _Editable()
    parser.feed(page)
    return parser.fields


async def edit_inline(
    client: AdminClient,
    collection: str,
    doc_id: Any,
    changes: dict[str, str] | None = None,
    *,
    null: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Change a document as a person does on its page: read the old text of each field from the page, send the new
    text (`changes`) or a null (`null`): the result entry of the answer."""
    page = await client.get(f"/c/{collection}/d/{doc_id}")
    assert page.status_code == 200, page.text[:600]
    offered = editable_fields(page.text)
    fields: list[dict[str, Any]] = []
    for name, text in (changes or {}).items():
        assert name in offered, f"{name} has no pencil on the page"
        fields.append(
            {"name": name, "old": offered[name]["data-old"], "new": text}
        )
    for name in null:
        assert name in offered, f"{name} has no pencil on the page"
        fields.append(
            {
                "name": name,
                "old": offered[name]["data-old"],
                "new": offered[name]["data-old"],
                "null": True,
            }
        )
    response = await client.post(
        f"/c/{collection}/inline",
        json={"documents": [{"id": str(doc_id), "fields": fields}]},
        headers=token_of(client),
    )
    assert response.status_code == 200, response.text
    (result,) = response.json()["results"]
    return result


async def inline_edit(
    client: AdminClient,
    collection: str,
    doc_id: Any,
    name: str,
    old: str,
    new: str,
) -> dict[str, Any]:
    """Change one field in place: the result entry of the answer."""
    response = await client.post(
        f"/c/{collection}/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [{"name": name, "old": old, "new": new}],
                }
            ]
        },
        headers=token_of(client),
    )
    assert response.status_code == 200, response.text
    (result,) = response.json()["results"]
    return result


async def sign_in(
    client: AdminClient, name: str, password: str, secret: str
) -> None:
    """Sign a person in on a server panel and carry the page token of the
    session on the client, as the page of a browser does."""
    answer = await client.post(
        "/login",
        data={"username": name, "password": password},
        headers={"x-csrf-token": login_csrf(secret)},
    )
    assert answer.status_code == 303, answer.text[:300]
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)


def another_browser(client: AdminClient) -> AdminClient:
    """A new browser (own cookies) on the panel of `client`: the caller closes it."""
    other = AdminClient(
        transport=httpx2.ASGITransport(app=client.app),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
        follow_redirects=False,
    )
    other.app = client.app
    return other
