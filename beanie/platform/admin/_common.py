"""Small things every admin page needs: addresses, messages, opening a collection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, urlencode
from uuid import UUID

from bson import Binary, Decimal128, ObjectId
from fastapi import Request
from fastapi.responses import HTMLResponse

from beanie._codec.ids import id_text
from beanie._modes import RunMode
from beanie._rights import Right
from beanie.exceptions import PolicyError
from beanie.platform.access import describe_error
from beanie.platform.access._service import CollectionInfo, DataService
from beanie.platform.admin._browse import coerce
from beanie.platform.admin._keys import Who
from beanie.platform.admin._security import SCOPE_PRINCIPAL
from beanie.platform.introspection._ir import FieldSchema, Scalar, TypeRef

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

Render = Callable[..., Awaitable[HTMLResponse]]

INLINE_ROUTE = "/c/{collection}/inline"


def check_right(
    service: DataService, collection: str, right: Right
) -> str | None:
    """Return None if `right` is allowed on `collection`, else the PolicyError
    message and hint from the access core."""
    try:
        service.require_right(collection, right)
    except PolicyError as error:
        return describe_error(error)
    return None


def tool_refusal(right: Right) -> str:
    """The PolicyError message and hint for a missing tool-level right."""
    return describe_error(DataService.missing_tool(right))


def capped(service: DataService, wanted: int) -> int:
    """A fixed number of rows a page needs, within the limit of the policy."""
    return min(wanted, service.policy.max_limit)


def who(request: Request) -> str | None:
    """The key of the person asking, if the panel knows people: their id (see
    `Principal.person_key`), so a renamed person keeps their keys, chats, saved queries,
    notebooks and journal entries. None in the local mode."""
    principal = request.scope.get(SCOPE_PRINCIPAL)
    if principal is None or principal.local:
        return None
    return principal.person_key


def name_of(request: Request) -> str | None:
    """The name to show for the person asking (never a key); None in the
    local mode."""
    principal = request.scope.get(SCOPE_PRINCIPAL)
    if principal is None or principal.local:
        return None
    return str(principal.name)


def person_name(user: str, people: Mapping[str, str]) -> str:
    """The current name of the person with this id; the id itself when no
    such person exists (any more)."""
    return people.get(user, user)


def who_of(request: Request) -> Who:
    """The person and the session asking: the key of what is kept in memory
    for them (the chat and the keys of the assistant)."""
    principal = request.scope.get(SCOPE_PRINCIPAL)
    name = who(request)
    session = (principal.session or "") if principal is not None else ""
    return name, session


def link(
    request: Request, path: str, params: list[tuple[str, str]] | None = None
) -> str:
    """An address inside the panel, correct when it is mounted under a prefix."""
    base = request.scope.get("root_path", "").rstrip("/")
    query = urlencode(params or [])
    return f"{base}{path}" + (f"?{query}" if query else "")


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a collection cannot be opened: the status, and the words."""

    status: int
    heading: str
    message: str


UNREACHABLE = "The database cannot be reached"

# the request scope keeps what the guard opened, so a handler does not ask twice
OPENED = "beanie_opened"


async def check_collection(
    state: AdminState, request: Request, collection: str
) -> tuple[DataService | None, Refusal | None]:
    """
    The service for a collection, or the reason the person cannot open it:
    no database (503), no such collection (404), no right to view its model
    (403). The one place that decides this; the guard and every page use it.
    """
    opened = request.scope.get(OPENED)
    if opened is not None and opened[0] == collection:
        return opened[1], None
    service = await state.ensure(request)
    if service is None:
        return None, Refusal(503, UNREACHABLE, state.error or UNREACHABLE)
    if collection not in await service.collection_names():
        if (
            state.config.run is RunMode.LOCAL
            and state.models.view(collection) is not None
            and not service.policy.collection_allowed(collection)
        ):
            return None, Refusal(
                404,
                "This collection is not available",
                f"The collection '{collection}' is not available under this "
                "policy.",
            )
        return None, Refusal(
            404,
            "There is no such collection",
            f"You cannot open a collection called {collection}. A "
            "collection is shown only with a model: give it with --models "
            "(make the models with `beanie generate models` or `beanie "
            "generate app`).",
        )
    return service, None


def opener(state: AdminState, render: Render) -> Callable[..., Any]:
    """
    A function that opens a collection for a request: the service when all is
    well, otherwise the page to show instead (no database, no such collection).
    """

    async def open_collection(
        request: Request, collection: str
    ) -> tuple[DataService | None, HTMLResponse | None]:
        service, refusal = await check_collection(state, request, collection)
        if refusal is not None:
            return None, await render(
                request,
                "error.html",
                status=refusal.status,
                heading=refusal.heading,
                message=refusal.message,
            )
        return service, None

    return open_collection


def collection_rows(
    state: AdminState,
    collections: list[CollectionInfo],
    *,
    include_hidden: bool = False,
) -> list[dict[str, Any]]:
    """
    The collections this person may see, with what they may do in each: the
    rows of the home page and the list of the API. A model the person may not
    view is left out; so is a model marked `hidden`, unless `include_hidden`.
    """
    rows: list[dict[str, Any]] = []
    for info in collections:
        view = state.models.view(info.name)
        if view is None:
            rows.append(
                {
                    "name": info.name,
                    "label": info.name,
                    "can": info.rights,
                }
            )
            continue
        if view.hidden and not include_hidden:
            continue
        rows.append(
            {
                "name": info.name,
                "label": view.model_label,
                "can": set(info.rights),
            }
        )
    return rows


_EMPTY_ID_SEGMENT = "~"


def encode_doc_id(doc_id: Any) -> str:
    """Encode a document id as one URL path segment that survives ASGI
    percent-decoding and browser dot-segment normalisation without colliding
    with sub-routes (`/delete`, `/in`, `/peek`, `/file`)."""
    text = doc_id if isinstance(doc_id, str) else id_text(doc_id)
    if text == "":
        return _EMPTY_ID_SEGMENT
    first = quote(text, safe="").replace("~", "%7E")
    if text in (".", ".."):
        first = "%2E" * len(text)
    return quote(first, safe="")


def decode_doc_id(segment: str) -> str:
    """Inverse of `encode_doc_id` after ASGI has percent-decoded the path once."""
    if segment == _EMPTY_ID_SEGMENT:
        return ""
    return unquote(segment)


def doc_path(collection: str, doc_id: Any, suffix: str = "") -> str:
    """The path to one document (or one of its sub-routes, e.g. `/delete`)."""
    return f"/c/{quote(collection, safe='')}/d/{encode_doc_id(doc_id)}{suffix}"


_SCALAR_TYPES: dict[str, type[Any]] = {
    "objectId": ObjectId,
    "string": str,
    "double": float,
    "decimal": Decimal128,
    "bool": bool,
    "date": datetime,
    "null": type(None),
}


def _matches_type_ref(value: Any, ref: TypeRef) -> bool:
    if not isinstance(ref, Scalar):
        return True
    kind = ref.bson_type
    if kind in ("int", "long"):
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "binData":
        if ref.subtype in (3, 4):
            return isinstance(value, UUID) or (
                isinstance(value, Binary) and value.subtype in (3, 4)
            )
        return isinstance(value, bytes | Binary)
    expected = _SCALAR_TYPES.get(kind)
    return True if expected is None else isinstance(value, expected)


def matches_declared_id_type(
    doc_id: Any, declared_types: Sequence[TypeRef]
) -> bool:
    """Whether a stored `_id` matches the collection's declared `_id` type."""
    if not declared_types:
        return True
    return any(_matches_type_ref(doc_id, ref) for ref in declared_types)


def tab_links(request: Request, collection: str) -> dict[str, str]:
    """The addresses of the tabs of a collection."""
    base = f"/c/{quote(collection, safe='')}"
    return {
        "documents": link(request, base),
        "schema": link(request, base + "/schema"),
        "indexes": link(request, base + "/indexes"),
        "stats": link(request, base + "/stats"),
        "query": link(request, base + "/query"),
        "analysis": link(request, base + "/analysis"),
    }


TOO_LARGE_HINT = (
    "Change it with a write by query that names only the fields to change, "
    "or raise max_response_bytes in the policy."
)


def too_large(service: DataService) -> str:
    """What is said of a document over the response limit."""
    limit = service.policy.max_response_bytes
    return f"the document is larger than the response limit ({limit} bytes)"


def too_large_note(service: DataService) -> str:
    """Why a document over the response limit has no editor on its page."""
    text = too_large(service)
    return f"{text[0].upper()}{text[1:]}, so it cannot be edited here. {TOO_LARGE_HINT}"


async def fetch_document(
    service: DataService,
    collection: str,
    doc_id: str,
    *,
    with_deleted: bool = False,
    whole_strings: bool = True,
) -> Any | None:
    """
    One document by the text of its id, read as the id type of the collection.
    `with_deleted` also finds a document a soft delete marked. Long strings
    are read whole, because the page that edits, copies or deletes the
    document works on what was read; a page that only shows it passes
    `whole_strings=False`. A document larger than the response limit is
    refused, never read as missing.
    """
    wanted = coerce(
        doc_id,
        FieldSchema("_id", service.id_type(collection)),
        document_id=True,
    )
    flt: dict[str, Any] = {"_id": wanted}
    found = await service.find(
        collection,
        flt,
        limit=1,
        with_deleted=with_deleted,
        whole_strings=whole_strings,
    )
    if not found.documents and found.truncated:
        raise PolicyError(
            too_large(service),
            hint=TOO_LARGE_HINT,
        )
    return found.documents[0] if found.documents else None


def is_shortened(value: Any, limit: int) -> bool:
    """Whether a value read for a page carries a shortened string: a string
    the page shows longer than `limit` (`Policy.max_string_len`) is the cut
    text and its note, which only a shortened string can be."""
    if isinstance(value, str):
        return len(value) > limit
    if isinstance(value, Mapping):
        return any(is_shortened(inner, limit) for inner in value.values())
    if isinstance(value, list | tuple):
        return any(is_shortened(inner, limit) for inner in value)
    return False


async def whole_for_editing(
    service: DataService,
    collection: str,
    documents: Sequence[Mapping[str, Any]],
    key: Callable[[Any], Any],
    *,
    with_deleted: bool,
) -> dict[Any, Mapping[str, Any] | None]:
    """
    The documents of a page that carry a shortened string, read again whole
    (one read), by `key` of their id: an editor must hold what is stored, not
    the text a page shows. A document the read cannot return (it is over the
    response limit) is `None`: it gets no editor.
    A document without a shortened string is not in the answer.
    """
    limit = service.policy.max_string_len
    short = [d for d in documents if is_shortened(d, limit)]
    if not short:
        return {}
    declared_types = service.id_type(collection)
    whole: dict[Any, Mapping[str, Any] | None] = {
        key(d["_id"]): None for d in short
    }
    readable = [
        d for d in short if matches_declared_id_type(d["_id"], declared_types)
    ]
    if not readable:
        return whole
    found = await service.find(
        collection,
        {"_id": {"$in": [d["_id"] for d in readable]}},
        limit=len(readable),
        with_deleted=with_deleted,
        whole_strings=True,
    )
    for document in found.documents:
        whole[key(document["_id"])] = document
    return whole


async def open_names(service: DataService | None) -> set[str]:
    """The collections this person may open as a set, and none without a data
    service (a database that cannot be reached opens nothing)."""
    return (
        set(await service.collection_names()) if service is not None else set()
    )


async def collection_rights(
    service: DataService, collection: str
) -> frozenset[Right]:
    """What the role may do on a collection: the one place that says it."""
    for info in await service.collections():
        if info.name == collection:
            return frozenset(info.rights)
    return frozenset()
