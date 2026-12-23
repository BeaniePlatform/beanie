"""Feature tests for editing, deleting, adding documents, refusals, and journal safety."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._editing import guard_filter
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    failpoint_database,
    keep_edit_log_in_database,
    open_admin_client,
    with_edit_log_in_database,
)
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
FIRST = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
GONE_ID = "64b64b64b64b64b64b64b64b"

REFUSAL_ROUTES = [
    ("get", "/c/{c}/d/{d}/delete"),
    ("post", "/c/{c}/d/{d}/delete"),
    ("get", "/c/{c}/delete"),
    ("post", "/c/{c}/delete"),
    ("get", "/c/{c}/new"),
    ("post", "/c/{c}/new/save"),
]
REFUSAL_IDS = [
    f"{method}-{path.split('}', 1)[-1] or '/'}"
    for method, path in REFUSAL_ROUTES
]

DOCUMENT_ROUTES = [
    ("get", "/c/orders/d/{d}"),
    ("get", "/c/orders/d/{d}/delete"),
    ("post", "/c/orders/d/{d}/delete"),
]


class Order(Document):
    num: int = 0
    status: str = ""
    total: float = 0.0
    created_at: dt.datetime | None = None
    note: str | None = None
    address: dict[str, Any] = {}
    password: str = ""

    class Settings:
        name = "orders"
        use_state_management = True


class FlagsRow(Document):
    on: bool
    name: str

    class Settings:
        name = "flags"


class NotesRow(Document):
    text: str

    class Settings:
        name = "notes"


MODELS: tuple[type[Document], ...] = (
    Order,
    FlagsRow,
    NotesRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, Order)
    await scratch_db["orders"].insert_many(
        [
            {
                "num": i,
                "status": "paid" if i % 2 else "shipped",
                "total": float(i * 10),
                "created_at": FIRST + dt.timedelta(days=i),
                "note": None,
                "address": {"city": "Rome"},
                "password": f"secret-{i}",
            }
            for i in range(6)
        ]
    )
    return scratch_db


async def _one(db: AsyncDatabase[Any], **filter_: Any) -> dict[str, Any]:
    doc = await db["orders"].find_one(filter_)
    assert doc is not None
    return doc


async def _journal(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        e
        async for e in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]


def _body(response: httpx2.Response, status: int = 200) -> str:
    assert response.status_code == status, response.text[:500]
    return response.text


async def _posted(
    client: AdminClient, path: str, **data: Any
) -> httpx2.Response:
    return await client.post(path, data=data, headers=TOKEN)


async def _call(
    client: AdminClient, method: str, path: str, **data: Any
) -> httpx2.Response:
    if method == "get":
        return await client.get(path)
    return await client.post(path, data=data, headers=TOKEN)


async def test_the_document_page_offers_every_field_for_editing_in_place(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=3)
    page = _body(await client.get(f"/c/orders/d/{doc['_id']}"))
    assert set(editable_fields(page)) == {
        "num",
        "status",
        "total",
        "created_at",
        "note",
        "address",
        "address.city",
        "password",
    }


async def test_booleans_are_a_choice_and_text_stays_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["flags"].insert_one({"on": True, "name": "x"})
    client = await make_client(models=MODELS)
    doc = await scratch_db["flags"].find_one()
    assert doc is not None
    offered = editable_fields(
        _body(await client.get(f"/c/flags/d/{doc['_id']}"))
    )
    assert offered["on"]["data-widget"] == "bool"
    assert offered["on"]["data-old"] == "true"
    assert offered["name"]["data-widget"] == "text"


async def test_a_missing_document_is_a_404(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    assert (await client.get(f"/c/orders/d/{ObjectId()}")).status_code == 404


@pytest.mark.parametrize(
    "mode, edit, delete, new",
    [
        (Mode.FULL, True, 200, 200),
        (Mode.NO_DELETE, True, 403, 200),
        (Mode.READ_ONLY, False, 403, 403),
    ],
)
async def test_the_mode_decides_what_can_be_opened(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    mode: Mode,
    edit: bool,
    delete: int,
    new: int,
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=mode), models=[Order])
    doc = await _one(shop, num=1)
    base = f"/c/orders/d/{doc['_id']}"
    assert (await client.get(base + "/delete")).status_code == delete
    assert (await client.get("/c/orders/new")).status_code == new
    page = _body(await client.get(base))
    assert ("data-inline" in page) is edit
    assert ("/delete" in page) is (delete == 200)


async def test_a_mode_without_writes_cannot_post_either(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY), models=[Order]
    )
    doc = await _one(shop, num=1)
    base = f"/c/orders/d/{doc['_id']}"
    inline = await client.post(
        "/c/orders/inline",
        json={"documents": [{"id": str(doc["_id"]), "fields": []}]},
        headers=TOKEN,
    )
    assert inline.status_code == 403
    assert (await _posted(client, base + "/delete")).status_code == 403
    assert (
        await _posted(client, "/c/orders/new/save", mode="json", document="{}")
    ).status_code == 403
    assert await shop["orders"].count_documents({}) == 6
    assert SERVICE_COLLECTION not in await shop.list_collection_names()


async def test_saving_changes_only_the_changed_fields_and_keeps_the_rest(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    before = await _one(shop, num=3)
    saved = await edit_inline(
        client,
        "orders",
        before["_id"],
        {"status": "refunded", "num": "33"},
    )
    assert saved["status"] == "saved"
    after = await _one(shop, _id=before["_id"])
    assert after["status"] == "refunded"
    assert after["num"] == 33
    assert isinstance(after["num"], int)
    for untouched in ("total", "created_at", "note", "address", "password"):
        assert after[untouched] == before[untouched]


async def test_what_the_user_cannot_see_survives_an_edit(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    before = await _one(shop, num=4)
    await edit_inline(client, "orders", before["_id"], {"status": "x"})
    assert (await _one(shop, _id=before["_id"]))["password"] == "secret-4"


async def test_the_change_is_in_the_journal_with_the_names_and_no_values(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    before = await _one(shop, num=3)
    await edit_inline(client, "orders", before["_id"], {"status": "refunded"})
    [entry] = await _journal(shop)
    assert entry["action"] == "change"
    assert entry["status"] == "done"
    assert entry["affected"] == 1
    assert entry["collection"] == "orders"
    assert entry["doc_ids"] == [before["_id"]]
    assert entry["detail"]["changes"]["status"] == {"changed": True}
    assert "paid" not in str(entry["detail"])
    assert "refunded" not in str(entry["detail"])
    assert "closed" in entry


async def test_the_document_page_confirms_and_the_history_lists_the_change(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    before = await _one(shop, num=3)
    saved = await edit_inline(
        client, "orders", before["_id"], {"status": "refunded"}
    )
    page = _body(
        await client.get(f"/c/orders/d/{before['_id']}?flash={saved['flash']}")
    )
    assert (
        "Saved by object: the hooks of the model were skipped (run_hooks is off). The change is in the edit log."
        in page
    )
    history = _body(
        await client.get(f"/c/orders/d/{before['_id']}?view=history")
    )
    assert "status changed" in history
    assert "local owner" in history
    assert ">you<" not in history
    assert "done" in history


async def test_a_document_without_changes_has_an_empty_history(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=1)
    page = _body(await client.get(f"/c/orders/d/{doc['_id']}?view=history"))
    assert "No changes were made through the panel yet." in page


async def test_the_write_itself_is_guarded_by_the_old_values(
    shop: AsyncDatabase[Any],
) -> None:
    before = await _one(shop, num=3)
    values = {"status": "mine"}
    await shop["orders"].update_one(
        {"_id": before["_id"]}, {"$set": {"status": "theirs"}}
    )
    service = DataService(
        shop, Policy(mode=Mode.FULL), models={"orders": Order}
    )
    with pytest.raises(PolicyError) as caught:
        await service.update(
            "orders",
            guard_filter(before, values),
            {"$set": values},
            many=False,
            expected_count=1,
        )
    assert "expected" in str(caught.value).lower()
    assert caught.value.beanie_hint
    assert "filter" in caught.value.beanie_hint.lower() or (
        "count" in caught.value.beanie_hint.lower()
    )
    assert (await _one(shop, _id=before["_id"]))["status"] == "theirs"


async def test_saving_needs_the_token(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=1)
    response = await client.post(f"/c/orders/d/{doc['_id']}/delete", data={})
    assert response.status_code == 403
    inline = await client.post(
        "/c/orders/inline",
        json={"documents": [{"id": str(doc["_id"]), "fields": []}]},
    )
    assert inline.status_code == 403
    assert (await client.post("/c/orders/delete", data={})).status_code == 403
    assert (
        await client.post("/c/orders/new/save", data={})
    ).status_code == 403


async def test_nothing_is_changed_when_the_journal_cannot_be_written() -> None:
    async with failpoint_database() as db:
        await init_on(db, Order)
        await db["orders"].insert_many(
            [{"num": i, "status": "paid"} for i in range(6)]
        )
        before = await _one(db, num=3)
        async with open_admin_client(db, models=[Order]) as client:
            await keep_edit_log_in_database(client)
            async with failpoint(
                db.client,
                data={"failCommands": ["insert"], "errorCode": 13},
            ):
                result = await edit_inline(
                    client, "orders", before["_id"], {"status": "refunded"}
                )
                assert result["status"] == "error"
                assert "needs the right to write" in result["errors"][0]
                deleted = await _posted(
                    client, f"/c/orders/d/{before['_id']}/delete"
                )
                assert deleted.status_code == 503
                added = await _posted(
                    client,
                    "/c/orders/new/save",
                    mode="json",
                    document='{"num": 99}',
                )
                assert added.status_code == 503
        assert await _one(db, _id=before["_id"]) == before
        assert await db["orders"].count_documents({}) == 6


async def test_the_journal_is_written_before_the_change() -> None:
    async with failpoint_database() as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"num": 3, "status": "paid"})
        before = await _one(db, num=3)
        async with open_admin_client(db, models=[Order]) as client:
            await keep_edit_log_in_database(client)
            async with failpoint(
                db.client,
                mode={"times": 1},
                data={"failCommands": ["findAndModify"], "errorCode": 2},
            ):
                result = await edit_inline(
                    client, "orders", before["_id"], {"status": "refunded"}
                )
                assert result["status"] == "error"
        entries = await _journal(db)
        assert len(entries) == 1
        assert entries[0]["action"] == "change"
        assert entries[0]["status"] == "failed"
        assert (await _one(db, _id=before["_id"]))["status"] == "paid"


async def test_the_confirmation_shows_what_will_be_deleted(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=2)
    page = _body(await client.get(f"/c/orders/d/{doc['_id']}/delete"))
    assert "Delete 1 document from orders?" in page
    assert str(doc["_id"]) in page
    assert "cannot be undone" in page
    assert "Type" not in page


async def test_a_document_can_be_deleted_and_the_journal_keeps_it(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=2)
    response = await _posted(client, f"/c/orders/d/{doc['_id']}/delete")
    assert response.status_code == 303
    assert "flash=deleted" in response.headers["location"]
    assert await shop["orders"].find_one({"_id": doc["_id"]}) is None
    assert await shop["orders"].count_documents({}) == 5
    [entry] = await _journal(shop)
    assert entry["action"] == "delete"
    assert entry["status"] == "done"
    assert entry["detail"]["document"]["num"] == "..."
    assert "secret-" not in str(entry)
    again = await _posted(client, f"/c/orders/d/{doc['_id']}/delete")
    assert again.status_code == 404


async def test_deleting_many_needs_a_filter(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    response = await client.get("/c/orders/delete")
    assert "Add a filter first" in _body(response, 400)
    assert await shop["orders"].count_documents({}) == 6


async def test_the_count_must_be_typed_to_delete_many(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    page = _body(await client.get("/c/orders/delete?f=status|is|paid"))
    assert "Delete 3 documents from orders?" in page
    assert "Type <strong>3</strong>" in page
    wrong = await _posted(
        client,
        "/c/orders/delete",
        f="status|is|paid",
        confirm="2",
        expected_count="3",
    )
    assert "Type the number 3" in _body(wrong, 400)
    nothing = await _posted(client, "/c/orders/delete", f="status|is|paid")
    assert nothing.status_code == 400
    assert await shop["orders"].count_documents({}) == 6


async def test_everything_a_filter_matches_is_deleted_once_confirmed(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    response = await _posted(
        client,
        "/c/orders/delete",
        f="status|is|paid",
        confirm="3",
        expected_count="3",
    )
    assert response.status_code == 303
    assert await shop["orders"].count_documents({"status": "paid"}) == 0
    assert await shop["orders"].count_documents({"status": "shipped"}) == 3
    [entry] = await _journal(shop)
    assert entry["action"] == "delete"
    assert entry["doc_total"] == 3
    assert len(entry["doc_ids"]) == 3
    assert entry["affected"] == 3


async def test_too_many_documents_are_not_deleted_at_once(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    await shop["orders"].insert_many([{"num": 100 + i} for i in range(1100)])
    client = await make_client(models=[Order])
    page = _body(await client.get("/c/orders/delete?f=num|above|-1"))
    assert "more than 1000 documents" in page
    assert "Delete 1106" in page
    assert "btn-danger" not in page.split("<h1")[1]
    response = await _posted(
        client, "/c/orders/delete", f="num|above|-1", confirm="1106"
    )
    assert response.status_code == 400
    assert await shop["orders"].count_documents({}) == 1106


async def test_a_raw_filter_deletes_what_it_matches(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    raw = '{"num": {"$lt": 2}}'
    page = _body(await client.get("/c/orders/delete", params={"raw": raw}))
    assert "Delete 2 documents" in page
    await _posted(
        client, "/c/orders/delete", raw=raw, confirm="2", expected_count="2"
    )
    assert await shop["orders"].count_documents({}) == 4


async def test_the_table_offers_deleting_only_with_a_filter(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    plain = _body(await client.get("/c/orders"))
    assert "Delete what matches" not in plain
    filtered = _body(await client.get("/c/orders?f=status|is|paid"))
    assert "Delete what matches" in filtered
    assert "/c/orders/delete?f=status%7Cis%7Cpaid" in filtered
    assert "New document" in plain


async def test_a_delete_review_that_cannot_count_says_why() -> None:
    async with failpoint_database() as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many(
            [{"num": i, "status": "paid"} for i in range(4)]
        )
        doc = await _one(db, num=1)
        async with (
            open_admin_client(db, models=[Order]) as client,
            failpoint(
                db.client,
                data={"failCommands": ["aggregate", "count"], "errorCode": 2},
            ),
        ):
            await keep_edit_log_in_database(client)
            reply = await client.post(
                "/c/orders/delete",
                data={"ids": [str(doc["_id"])]},
                headers=TOKEN,
            )
        assert reply.status_code == 400
        assert "database refused" in reply.text
        assert await db["orders"].count_documents({}) == 4


async def test_ticked_ids_that_cannot_be_used_are_an_error_not_a_crash(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    reply = await client.get("/c/orders/delete?ids=not-an-id")
    assert reply.status_code == 200
    assert "is not a valid ObjectId" in reply.text
    many = await client.get(
        "/c/orders/delete?" + "&".join(f"ids={ObjectId()}" for _ in range(101))
    )
    assert many.status_code == 400
    assert "At most 100" in many.text
    assert await shop["orders"].count_documents({}) == 6


async def test_a_new_document_saves_directly_from_the_create_form(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    form = _body(await client.get("/c/orders/new"))
    assert 'name="document"' in form
    assert 'action="/c/orders/new/save"' in form
    saved = await _posted(
        client,
        "/c/orders/new/save",
        mode="json",
        document='{"num": 100, "status": "new"}',
    )
    assert saved.status_code == 303
    assert "flash=added_object" in saved.headers["location"]
    created = await _one(shop, num=100)
    assert created["status"] == "new"
    assert isinstance(created["_id"], ObjectId)
    assert saved.headers["location"].startswith(
        f"/c/orders/d/{created['_id']}"
    )
    [entry] = await _journal(shop)
    assert entry["action"] == "insert"
    assert entry["doc_ids"] == [created["_id"]]
    page = _body(await client.get(saved.headers["location"]))
    assert (
        "Added by object: the hooks of the model were skipped (run_hooks is off). The new document is in the edit log."
        in page
    )


@pytest.mark.parametrize(
    "text, reason",
    [
        ("{oops", "cannot be read"),
        ("[1]", "a document is a JSON object"),
        ('{"$set": 1}', "cannot start with $"),
    ],
)
async def test_a_document_that_cannot_be_read_comes_back(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    text: str,
    reason: str,
) -> None:
    client = await make_client(models=[Order])
    response = await _posted(
        client, "/c/orders/new/save", mode="json", document=text
    )
    page = _body(response, 400)
    assert reason in page
    assert "cannot be read" in page


async def test_a_document_that_is_not_json_says_what_to_write(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    page = _body(
        await _posted(
            client, "/c/orders/new/save", mode="json", document="{oops"
        ),
        400,
    )
    assert "Write the document as JSON" in page


@pytest.mark.parametrize("document", ["not json", "[1, 2]", ""])
async def test_a_posted_new_document_that_is_not_an_object_is_refused(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], document: str
) -> None:
    client = await make_client(models=[Order])
    reply = await _posted(
        client, "/c/orders/new/save", mode="json", document=document
    )
    assert reply.status_code == 400
    assert await shop["orders"].count_documents({}) == 6


async def test_an_id_that_is_taken_is_refused_and_recorded_as_failed(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=1)
    payload = f'{{"_id": {{"$oid": "{doc["_id"]}"}}, "num": 1}}'
    response = await _posted(
        client, "/c/orders/new/save", mode="json", document=payload
    )
    assert response.status_code == 400
    assert await shop["orders"].count_documents({}) == 6
    [entry] = await _journal(shop)
    assert entry["status"] == "failed"


async def test_a_copy_starts_from_the_document_without_its_id(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    doc = await _one(shop, num=2)
    page = _body(await client.get(f"/c/orders/new?copy={doc['_id']}"))
    assert "&#34;status&#34;: &#34;shipped&#34;" in page
    assert "&#34;_id&#34;" not in page
    assert "&#34;password&#34;: &#34;secret-2&#34;" in page
    gone = await client.get(f"/c/orders/new?copy={ObjectId()}")
    assert gone.status_code == 200
    assert "{" in gone.text


async def test_nothing_in_the_forms_becomes_markup(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    evil = "</textarea><script>alert(1)</script>"
    await scratch_db["notes"].insert_one({"text": evil})
    client = await make_client(models=MODELS)
    doc = await scratch_db["notes"].find_one()
    assert doc is not None
    page = _body(await client.get(f"/c/notes/d/{doc['_id']}"))
    assert "<script>alert(1)</script>" not in page
    await edit_inline(client, "notes", doc["_id"], {"text": evil + "!"})
    page = _body(await client.get(f"/c/notes/d/{doc['_id']}"))
    assert "<script>alert(1)</script>" not in page
    history = _body(await client.get(f"/c/notes/d/{doc['_id']}?view=history"))
    assert "<script>alert(1)</script>" not in history


async def test_htmx_shows_errors_and_conflicts_instead_of_dropping_them(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    page = _body(await client.get("/c/orders"))
    match = re.search(r'name="htmx-config" content=\'([^\']*)\'', page)
    assert match is not None
    assert "[45].." in match.group(1)


@pytest.mark.parametrize("method, path", REFUSAL_ROUTES, ids=REFUSAL_IDS)
async def test_a_collection_that_does_not_exist_is_a_404(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    method: str,
    path: str,
) -> None:
    client = await make_client(models=[Order])
    reply = await _call(client, method, path.format(c="nothing", d=GONE_ID))
    assert reply.status_code == 404
    assert "There is no such collection" in reply.text


@pytest.mark.parametrize("method, path", REFUSAL_ROUTES, ids=REFUSAL_IDS)
async def test_a_panel_that_only_reads_refuses_every_change(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    method: str,
    path: str,
) -> None:
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY), models=[Order]
    )
    row = await _one(shop, num=1)
    reply = await _call(
        client, method, path.format(c="orders", d=str(row["_id"])), ids="1"
    )
    assert reply.status_code == 403
    assert await shop["orders"].count_documents({}) == 6
    assert (await _one(shop, num=1))["status"] == "paid"


@pytest.mark.parametrize(
    "method, path",
    DOCUMENT_ROUTES,
    ids=[r[1].split("/")[-1] + r[0] for r in DOCUMENT_ROUTES],
)
async def test_a_document_that_is_not_there_is_said_so(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    method: str,
    path: str,
) -> None:
    client = await make_client(models=[Order])
    reply = await _call(client, method, path.format(d=GONE_ID))
    assert reply.status_code == 404
    assert "orders" in reply.text


@pytest.mark.parametrize("bad", ["not-an-id", "12"])
async def test_an_id_that_is_not_an_id_never_crashes_the_document_page(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], bad: str
) -> None:
    client = await make_client(models=[Order])
    reply = await client.get(f"/c/orders/d/{bad}")
    assert reply.status_code == 400
    assert "not a valid ObjectId" in reply.text
