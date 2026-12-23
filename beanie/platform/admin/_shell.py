"""
The shell around every page, as in the approved design: the address of the
database in the top bar, the jump search, and the side list with a count for
each collection, the saved queries and a note about the hidden collection.

The counts are the cheap estimates a collection keeps about itself, kept for
half a minute. The address never shows a login.
"""

from __future__ import annotations

import functools
import hashlib
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pymongo.errors import PyMongoError
from pymongo.uri_parser import parse_uri

from beanie.database import Database
from beanie.exceptions import AccessError, ExternalError
from beanie.platform.admin._common import (
    Render,
    doc_path,
    link,
    name_of,
    who,
)
from beanie.platform.admin._security import SCOPE_PRINCIPAL

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

COUNT_SECONDS = 30.0
MAX_JUMP_COLLECTIONS = 30
URI_HOSTS = re.compile(r"^mongodb(\+srv)?://([^/?]*)")
STATIC_DIR = Path(__file__).resolve().parent / "static"


@functools.lru_cache(maxsize=32)
def asset_version(name: str) -> str:
    """Short deterministic SHA-256 content hash (8 hex chars) for a static asset."""
    return hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:8]


def format_count(count: int | None) -> str:
    """A count as the side list writes it: 180, 3,204, 84.1k, 412k, 1.2M."""
    if count is None:
        return ""
    if count < 10_000:
        return str(count)
    if count < 100_000:
        value = round(count / 1_000, 1)
        if value < 100:
            return f"{value:g}k"
    if count < 999_500:
        return f"{round(count / 1_000):g}k"
    if count < 100_000_000:
        return f"{round(count / 1_000_000, 1):g}M"
    return f"{round(count / 1_000_000):g}M"


def hostport(uri: str | None) -> str | None:
    """
    `host:port` of the first server of a connection string, without a login.

    The hosts come from the pymongo parser, so a login is never taken for a
    host. A string pymongo refuses shows nothing.
    """
    if not uri:
        return None
    text = uri.strip()
    found = URI_HOSTS.match(text)
    if found is None:
        return None
    # mongodb+srv needs a DNS lookup to parse: read it as a plain list of
    # hosts instead, only to tell the host from the login
    plain = "mongodb://" + text.split("://", 1)[1] if found.group(1) else text
    try:
        nodes = parse_uri(plain, warn=False)["nodelist"]
    except (PyMongoError, ValueError):
        return None
    host, port = nodes[0]
    if ":" in host:  # an IPv6 address is written in brackets
        host = f"[{host}]"
    if found.group(1):  # mongodb+srv: a name only, there is no port to show
        # SRV takes no port: one that is written (even 27017) was a login
        # cut at a "/", or a mistake
        written = found.group(2).rpartition("@")[2].split(",")[0]
        return None if ":" in written else host
    return f"{host}:{port}"


class ShellCache:
    """What the shell asks of the database, kept for a short time."""

    def __init__(self) -> None:
        self._counts: dict[str, tuple[float, int | None]] = {}
        self._log_seen = False

    def invalidate_count(self, name: str) -> None:
        """Drop the cached count for one collection after a write."""
        self._counts.pop(name, None)

    async def counts(self, service: Any, names: list[str]) -> dict[str, str]:
        """
        The number beside each collection, as the service counts it (the
        cheap metadata count, or the rows a soft delete left unmarked).
        """
        now = time.monotonic()
        shown: dict[str, str] = {}
        for name in names:
            cached = self._counts.get(name)
            if cached is None or now - cached[0] > COUNT_SECONDS:
                try:
                    value = await service.listed_count(name)
                except (PyMongoError, AccessError):
                    # one collection that cannot be counted is shown as
                    # unknown; it must not hide the rest of the list
                    value = None
                cached = (now, value)
                self._counts[name] = cached
            shown[name] = format_count(cached[1])
        return shown

    async def log_exists(self, database: Any, name: str) -> bool:
        """
        Whether the service collection exists. Once it does the answer is
        kept; until then it is asked again, so the note changes at the first
        edit.
        """
        if self._log_seen:
            return True
        try:
            found = name in await Database(database).collections(
                include_system=True
            )
        except (PyMongoError, ExternalError):
            return False
        self._log_seen = found
        return self._log_seen


def viewer_of(request: Request) -> dict[str, Any]:
    """Who reads the saved queries: their own, or all for an administrator. A
    person is their id; the local mode has owner None."""
    principal = request.scope.get(SCOPE_PRINCIPAL)
    return {
        "user": who(request),
        "admin": bool(principal and principal.administrator),
    }


def reader_of(request: Request, on: set[str]) -> dict[str, Any]:
    """Who reads the saved queries and on which collections (`on`): only a
    query that reads nothing but collections this person may open is theirs
    to see."""
    return {**viewer_of(request), "on": on}


def keeper_of(request: Request, on: set[str]) -> dict[str, Any]:
    """Who saves a query: the person, with the name to show later, and the
    collections they may open (`on`)."""
    return {
        "user": viewer_of(request)["user"],
        "owner_name": name_of(request),
        "on": on,
    }


def saved_address(
    store: Any, request: Request, name: str, on: set[str]
) -> str:
    """The address the list uses for the query this person just saved: the
    name, or `owner/name` when another owner holds the name too."""
    viewer = viewer_of(request)
    return [
        row["address"]
        for row in store.entries(**viewer, on=on)
        if row["name"] == name.strip() and row["owner"] == viewer["user"]
    ][0]


def saved_nav(
    request: Request, store: Any, known: set[str]
) -> list[dict[str, str]]:
    """The saved queries for the side list, each linked to its collection;
    only the ones that read collections this person may open."""
    return [
        {
            "name": row["address"],
            "href": link(
                request,
                f"/c/{quote(row['collection'], safe='')}/query",
                [("use", row["address"])],
            ),
        }
        for row in store.entries(**viewer_of(request), on=known)
    ]


def match_collections(visible: list[str], text: str) -> list[str]:
    """Same name, else names that start with the text, else names with it."""
    lower = text.lower()
    chosen = [n for n in visible if n.lower() == lower]
    for test in (
        lambda n: n.lower().startswith(lower),
        lambda n: lower in n.lower(),
    ):
        if chosen:
            break
        chosen = [n for n in visible if test(n)]
    return chosen


async def find_by_id(
    service: Any, visible: list[str], text: str
) -> tuple[str, str] | None:
    """
    The first collection that has a document with this id, looking in the
    first `MAX_JUMP_COLLECTIONS`. A fault of the database is not "not found":
    it goes up and the panel answers with it. The text goes to
    the data service as it is: it turns it into the id type of each
    collection, so a collection with text ids is searched too.
    """
    for name in visible[:MAX_JUMP_COLLECTIONS]:
        try:
            found = await service.find(name, {"_id": text}, limit=1)
        except ExternalError:
            raise  # the database failed or refused: not "not found"
        except AccessError:
            continue  # the role may not read this collection
        if found.documents:
            return name, text
    return None


def add_jump_routes(app: FastAPI, state: AdminState, render: Render) -> None:
    @app.get("/jump", response_class=HTMLResponse, response_model=None)
    async def jump(request: Request, go: str = "") -> Any:
        text = go.strip()[:200]
        if not text:
            return RedirectResponse(link(request, "/"), status_code=303)
        service = await state.ensure(request)
        if service is None:
            return await render(
                request,
                "error.html",
                status=503,
                heading="The database cannot be reached",
                message=state.error,
            )
        visible = await service.collection_names()
        check = request.headers.get("x-jump-check") == "1"
        chosen = match_collections(visible, text)
        if len(chosen) == 1:
            target = link(request, f"/c/{quote(chosen[0], safe='')}")
            if check:
                return JSONResponse({"found": True, "url": target})
            return RedirectResponse(target, status_code=303)
        if len(chosen) > 1:
            if check:
                return JSONResponse(
                    {
                        "found": True,
                        "url": link(request, "/jump", [("go", text)]),
                    }
                )
            return await render(
                request,
                "jump.html",
                text=text,
                choices=[
                    {
                        "name": n,
                        "href": link(request, f"/c/{quote(n, safe='')}"),
                    }
                    for n in sorted(chosen)
                ],
            )
        document = await find_by_id(service, visible, text)
        if document is not None:
            name, wanted = document
            target = link(request, doc_path(name, wanted))
            if check:
                return JSONResponse({"found": True, "url": target})
            return RedirectResponse(target, status_code=303)
        if check:
            return JSONResponse({"found": False})
        searched = (
            "the collections you can open"
            if len(visible) <= MAX_JUMP_COLLECTIONS
            else f"the first {MAX_JUMP_COLLECTIONS} of the {len(visible)} "
            "collections you can open"
        )
        return await render(
            request,
            "error.html",
            status=404,
            heading="Nothing found",
            message=f"No collection is called or starts like {text[:80]!r}, and "
            f"no document has that id in {searched}.",
        )
