"""Feature tests for browse pages, filtering, sorting, error pages, failpoints, and duplicate-key redaction."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from bson import ObjectId
from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import ExternalError
from beanie.fields import Sensitive
from beanie.platform.access import describe_error
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._field_stats import compute_stats
from beanie.platform.admin._pages import json_text, table_text
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    failpoint_database,
    open_admin_client,
)
from tests.support.admin_flow import notice_of
from tests.support.database import init_on
from tests.support.failpoint import failpoint
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

CUSTOMER = ObjectId()
FIRST = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
GONE = "64b64b64b64b64b64b64b64b"
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
SECRET_EMAIL = "ed.secret@example.com"


class Contact(Document):
    email: Sensitive[str]

    class Settings:
        name = "contacts"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class MetricsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "metrics"


class NamedRow(Document):
    id: str
    v: str

    class Settings:
        name = "named"


class NotesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "notes"


class NumberedRow(Document):
    id: int
    v: str

    class Settings:
        name = "numbered"


class Address(BaseModel):
    city: str
    zip: int


class Item(BaseModel):
    sku: str
    qty: int


class OrdersRow(Document):
    n: int
    status: str
    total: float
    created_at: dt.datetime
    customer: ObjectId
    address: Address
    items: list[Item]
    password: str
    note: None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        name = "orders"


class MyOrdersRow(Document):
    v: int

    class Settings:
        name = "my orders"


MODELS: tuple[type[Document], ...] = (
    Contact,
    CustomersRow,
    MetricsRow,
    NamedRow,
    NotesRow,
    NumberedRow,
    OrdersRow,
    MyOrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["customers"].insert_one({"_id": CUSTOMER, "name": "Anna"})
    await scratch_db["orders"].insert_many(
        [
            {
                "n": i,
                "status": "paid" if i % 3 else "shipped",
                "total": float(i * 10),
                "created_at": FIRST + dt.timedelta(days=i),
                "customer": CUSTOMER,
                "address": {"city": "Rome", "zip": 100 + i},
                "items": [{"sku": f"sku-{i}", "qty": 1}],
                "password": f"secret-{i}",
                "note": None,
            }
            for i in range(30)
        ]
    )
    await scratch_db["orders"].create_index("status")
    return scratch_db


def _body(response: httpx2.Response) -> str:
    assert response.status_code == 200, response.text[:300]
    return response.text


def _rows(html: str) -> list[str]:
    return re.findall(
        r'<a class="id-link mono" href="[^"]*" title="([0-9a-f]+)"', html
    )


async def _first_id(client: AdminClient, **params: Any) -> str:
    page = _body(
        await client.get(
            "/c/orders", params={"size": 1, "view": "table", **params}
        )
    )
    return _rows(page)[0]


# ---------------------------------------------------------------- the table


async def test_a_collection_is_shown_as_a_table(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?view=table"))
    assert "orders" in html
    assert "<th" in html
    for column in ("_id", "address", "created_at"):
        assert f">{column}" in html
    assert len(_rows(html)) == 20
    assert "1&ndash;20" in html
    assert "30 documents, estimated" in html


async def test_the_side_list_marks_the_open_collection(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders"))
    assert r'class="nav-link active" href="/c/orders"' in html
    assert 'href="/c/customers"' in html


async def test_paging_moves_through_the_documents(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    page_one = _body(await client.get("/c/orders?view=table"))
    assert re.search(r"<a [^>]*>Next</a>", page_one)
    assert not re.search(r"<a [^>]*>Previous</a>", page_one)
    page_two = _body(await client.get("/c/orders?page=2&view=table"))
    assert len(_rows(page_two)) == 10
    assert "21&ndash;30" in page_two
    assert re.search(r"<a [^>]*>Previous</a>", page_two)
    assert not re.search(r"<a [^>]*>Next</a>", page_two)
    assert set(_rows(page_one)).isdisjoint(_rows(page_two))


async def test_the_page_size_can_be_changed_within_the_limits(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert (
        len(_rows(_body(await client.get("/c/orders?size=5&view=table")))) == 5
    )
    assert (
        len(_rows(_body(await client.get("/c/orders?size=1000&view=table"))))
        == 30
    )
    assert (
        len(_rows(_body(await client.get("/c/orders?size=0&view=table")))) == 1
    )


async def test_sorting_follows_the_column_and_flips(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    for sort, direction in (("n", 1), ("-n", -1)):
        expected = [
            str(d["_id"])
            async for d in shop["orders"].find().sort("n", direction).limit(3)
        ]
        page = _body(
            await client.get(
                "/c/orders", params={"sort": sort, "size": 3, "view": "table"}
            )
        )
        assert _rows(page) == expected
    html = _body(await client.get("/c/orders?sort=n&view=table"))
    assert "n &uarr;" in html or "n ↑" in html
    assert "sort=-n" in html


async def test_an_unknown_sort_field_is_a_notice_not_an_error(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?sort=ghost"))
    assert "cannot sort by" in html


# ------------------------------------------------------------------ filters


async def test_adding_a_filter_redirects_to_a_clean_address(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/orders", params={"field": "status", "op": "is", "value": "shipped"}
    )
    assert response.status_code == 303
    assert "f=status%7Cis%7Cshipped" in response.headers["location"]
    assert "field=" not in response.headers["location"]


async def test_a_filter_shows_as_a_chip_that_removes_itself(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=status|is|shipped&view=table"))
    assert "status = shipped" in html
    assert "10 matching" in html
    assert "exact count" in html
    assert len(_rows(html)) == 10
    match = re.search(r'class="chip-x" href="([^"]*)"', html)
    assert match is not None
    after = _body(await client.get(match.group(1)))
    assert "status = shipped" not in after
    assert "exact count" not in after


async def test_numbers_compare_as_numbers(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=n|above|25"))
    assert "4 matching" in html


async def test_conditions_are_anded(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=status|is|paid&f=n|below|5"))
    assert "n &lt; 5" in html
    assert "status = paid" in html
    assert "3 matching" in html


async def test_contains_is_a_text_search_and_safe(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert "10 matching" in _body(
        await client.get("/c/orders?f=status|contains|SHIP")
    )
    assert "0 matching" in _body(
        await client.get("/c/orders?f=status|contains|.*")
    )


async def test_exists_and_missing(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert "30 matching" in _body(
        await client.get("/c/orders?f=address.city|exists")
    )
    assert "0 matching" in _body(
        await client.get("/c/orders?f=address.city|missing")
    )


async def test_dates_are_compared_as_dates(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=created_at|above|2026-11-20"))
    assert "10 matching" in html


async def test_a_bad_condition_is_a_notice(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=nothing"))
    assert "is not a condition" in html
    html = _body(await client.get("/c/orders?f=n|sideways|3"))
    assert "unknown operator" in html


async def test_a_condition_added_without_a_value_is_a_notice(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    response = await client.get("/c/orders", params={"field": "n", "op": "is"})
    assert response.status_code == 200
    assert "needs a value" in response.text


async def test_a_raw_filter_is_used_as_it_is(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(
        await client.get("/c/orders", params={"raw": '{"n": {"$lt": 4}}'})
    )
    assert "4 matching" in html
    assert "{&#34;n&#34;: {&#34;$lt&#34;: 4}}" in html or "$lt" in html


async def test_a_broken_raw_filter_is_a_notice(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert "not valid JSON" in _body(
        await client.get("/c/orders", params={"raw": "{oops"})
    )
    assert "a JSON object" in _body(
        await client.get("/c/orders", params={"raw": "[1]"})
    )


async def test_the_policy_still_holds_for_a_raw_filter(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(
        await client.get("/c/orders", params={"raw": '{"$where": "1 == 1"}'})
    )
    assert "notice-danger" in html
    assert len(_rows(html)) == 0


async def test_an_empty_result_says_so(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders?f=status|is|nothing"))
    assert "No documents match this filter" in html


async def test_the_plan_names_the_index_or_a_scan(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    indexed = _body(await client.get("/c/orders/plan?f=status|is|paid"))
    assert "status_1" in indexed
    scanned = _body(await client.get("/c/orders/plan?f=n|is|3"))
    assert "reads the whole collection" in scanned
    unknown = _body(await client.get("/c/orders/plan?f=bad"))
    assert "not known" in unknown


# ------------------------------------------------------------- one document


async def test_a_document_shows_its_fields_with_types(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _first_id(client, sort="n")
    html = _body(await client.get(f"/c/orders/d/{doc_id}"))
    assert doc_id in html
    for word in ("status", "total", "created_at", "address", "items"):
        assert word in html
    for type_name in (
        "ObjectId",
        "string",
        "double",
        "date",
        "object",
        "array",
    ):
        assert type_name in html
    assert "fd-1" in html
    assert "Rome" in html
    assert "sku-0" in html


async def test_an_id_field_links_to_the_document_it_points_at(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _first_id(client)
    html = _body(await client.get(f"/c/orders/d/{doc_id}"))
    assert f'href="/c/customers/d/{CUSTOMER}"' in html
    customer = _body(await client.get(f"/c/customers/d/{CUSTOMER}"))
    assert "Anna" in customer


async def test_null_is_shown_as_null(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get(f"/c/orders/d/{await _first_id(client)}"))
    assert re.search(r"cell-null[^>]*>\s*null", html)


async def test_the_json_view_shows_the_document_as_extended_json(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    doc_id = await _first_id(client)
    html = _body(await client.get(f"/c/orders/d/{doc_id}?view=json"))
    assert "$oid" in html
    assert "&#34;status&#34;" in html or "&quot;status&quot;" in html


async def test_a_missing_document_is_a_404_page(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    response = await client.get(f"/c/orders/d/{ObjectId()}")
    assert response.status_code == 404
    assert "no such document" in response.text


async def test_a_strange_id_is_answered_not_crashed(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    for strange in (
        "%3Cscript%3Ealert(1)%3C%2Fscript%3E",
        "not-an-id",
        "%00",
        "a%2Fb",
    ):
        response = await client.get(f"/c/orders/d/{strange}")
        assert response.status_code in (400, 404), strange
        assert "<script>alert(1)</script>" not in response.text


async def test_collections_with_other_kinds_of_id_work(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["numbered"].insert_many(
        [{"_id": 1, "v": "a"}, {"_id": 2, "v": "b"}]
    )
    await scratch_db["named"].insert_one({"_id": "ann", "v": "c"})
    client = await make_client()
    assert "a" in _body(await client.get("/c/numbered/d/1"))
    assert "c" in _body(await client.get("/c/named/d/ann"))


async def test_an_unknown_collection_is_a_404_page(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    response = await client.get("/c/ghost")
    assert response.status_code == 404
    assert "no such collection" in response.text
    assert (await client.get("/c/ghost/d/1")).status_code == 404


async def test_the_service_collection_cannot_be_opened(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["_beanie_admin"].insert_one({"n": 1})
    client = await make_client()
    assert (await client.get("/c/_beanie_admin")).status_code == 404
    assert (await client.get("/c/system.users")).status_code == 404


async def test_collection_names_with_odd_characters_round_trip(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["my orders"].insert_one({"v": 1})
    client = await make_client()
    index = _body(await client.get("/"))
    assert 'href="/c/my%20orders"' in index
    assert "my orders" in _body(await client.get("/c/my%20orders"))


# ------------------------------------------------------------------ markup


async def test_nothing_a_document_holds_becomes_markup(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    evil = "<script>alert(1)</script>"
    await scratch_db["notes"].insert_one(
        {
            "text": evil,
            evil.replace("script", "img"): evil,
            "nested": {"<b>": evil},
        }
    )
    client = await make_client()
    table = _body(await client.get("/c/notes"))
    assert evil not in table
    doc = await scratch_db["notes"].find_one()
    assert doc is not None
    doc_id = str(doc["_id"])
    for view in ("fields", "json"):
        page = _body(await client.get(f"/c/notes/d/{doc_id}?view={view}"))
        assert "<script>alert(1)</script>" not in page
        assert "<img>" not in page
    assert "&lt;script&gt;" in _body(await client.get(f"/c/notes/d/{doc_id}"))


async def test_filter_values_are_escaped_in_chips_and_the_raw_box(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(
        await client.get(
            "/c/orders", params={"f": "status|is|<script>x</script>"}
        )
    )
    assert "<script>x</script>" not in html
    raw = _body(
        await client.get(
            "/c/orders",
            params={"raw": '{"a": "</textarea><script>x</script>"}'},
        )
    )
    assert "</textarea><script>x" not in raw


async def test_a_filter_narrows_the_pages_to_the_matching_rows(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    page = _body(
        await client.get(
            "/c/orders",
            params={"f": "status|is|shipped", "size": 100, "view": "table"},
        )
    )
    assert len(_rows(page)) == 10


async def test_the_pages_need_the_key_too(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(signed_in=False)
    for path in (
        "/c/orders",
        f"/c/orders/d/{ObjectId()}",
        "/c/orders/plan",
    ):
        assert (await client.get(path)).status_code == 401, path


async def test_pages_use_boosted_navigation(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert 'hx-boost="true"' in _body(await client.get("/c/orders"))


async def test_read_only_mode_still_browses(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    assert len(_rows(_body(await client.get("/c/orders?view=table")))) == 20


# ------------------------------------------------------------- text helpers


def test_a_value_is_typed_into_a_condition_as_true_3_or_text() -> None:
    assert json_text(True) == "true"
    assert json_text(False) == "false"
    assert json_text(3) == "3"
    assert json_text("a b") == "a b"


def test_a_value_becomes_one_text_for_a_csv_file() -> None:
    assert table_text({"a": [1, 2]}) == '{"a": [1, 2]}'
    assert table_text([1, "é"]) == '[1, "é"]'
    assert table_text(None) == "null"
    assert table_text("plain") == "plain"
    assert "2026-11-01" in table_text(FIRST)


# ---------------------------------------------------------- missing & faults


@pytest.mark.parametrize(
    "path",
    [
        "/c/nothing/d/{d}/in?path=a",
        "/c/nothing/plan",
        "/c/nothing/d/{d}/file?path=a",
    ],
)
async def test_a_page_of_a_collection_that_does_not_exist_is_a_404(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], path: str
) -> None:
    client = await make_client()
    reply = await client.get(path.format(d=GONE))
    assert reply.status_code == 404
    assert "There is no such collection" in reply.text


async def test_a_nested_page_and_a_file_say_when_the_document_cannot_be_read() -> (
    None
):
    async with failpoint_database() as db:
        await init_on(db, OrdersRow, skip_indexes=True)
        inserted = await db["orders"].insert_one(
            {"n": 1, "address": {"city": "Rome"}}
        )
        doc_id = inserted.inserted_id
        async with open_admin_client(db, models=[OrdersRow]) as client:
            await client.get("/c/orders")
            async with failpoint(
                db.client, data={"failCommands": ["find"], "errorCode": 2}
            ):
                nested = await client.get(
                    f"/c/orders/d/{doc_id}/in?path=address"
                )
                assert nested.status_code == 400
                assert "This cannot be shown" in nested.text
                assert "Traceback" not in nested.text
                named = await client.get(f"/c/orders/d/{doc_id}/file?path=a")
                assert named.status_code == 400
                assert "cannot be read" in named.text


async def test_the_pages_say_when_the_database_cannot_be_reached(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(uri=closed_dsn("unreachable", timeout_ms=100))
    row = ObjectId()
    for path in ("/c/orders", f"/c/orders/d/{row}"):
        reply = await client.get(path)
        assert reply.status_code == 503, path
        assert "The database cannot be reached" in reply.text


async def test_the_plan_says_it_is_not_known_when_the_server_cannot_explain() -> (
    None
):
    async with failpoint_database() as db:
        await init_on(db, OrdersRow, skip_indexes=True)
        await db["orders"].insert_one({"status": "paid"})
        async with open_admin_client(db, models=[OrdersRow]) as client:
            await client.get("/c/orders")
            async with failpoint(
                db.client, data={"failCommands": ["explain"], "errorCode": 2}
            ):
                reply = await client.get("/c/orders/plan?f=status%7Cis%7Cpaid")
                assert reply.status_code == 200
                assert "how it is read is not known" in reply.text


async def test_a_page_still_opens_when_the_schema_cannot_be_read() -> None:
    async with failpoint_database() as db:
        await init_on(db, OrdersRow, skip_indexes=True)
        await db["orders"].insert_one({"status": "paid"})
        async with (
            open_admin_client(db, models=[OrdersRow]) as client,
            failpoint(
                db.client,
                data={"failCommands": ["listIndexes"], "errorCode": 2},
            ),
        ):
            reply = await client.get("/c/orders")
            assert reply.status_code == 200
            assert "Traceback" not in reply.text


# --------------------------------------------------- duplicate-key redaction


async def test_a_new_document_that_breaks_a_unique_index_shows_no_value(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, Contact)
    await scratch_db["contacts"].create_index("email", unique=True)
    await scratch_db["contacts"].insert_one({"email": SECRET_EMAIL})
    client = await make_client(models=[Contact])
    response = await client.post(
        "/c/contacts/new/save",
        data={"mode": "json", "document": f'{{"email": "{SECRET_EMAIL}"}}'},
        headers=TOKEN,
    )
    assert response.status_code == 400
    assert SECRET_EMAIL not in notice_of(response.text)
    assert "keyValue" not in response.text
    assert "refused the request" in response.text


async def test_the_text_of_the_panel_for_a_wrapped_duplicate_has_no_value(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["contacts"].create_index("email", unique=True)
    await scratch_db["contacts"].insert_one({"email": SECRET_EMAIL})
    await init_on(scratch_db, Contact)
    with pytest.raises(ExternalError) as caught:
        await Contact(email=Sensitive(SECRET_EMAIL)).insert()
    text = describe_error(caught.value)
    assert SECRET_EMAIL not in text
    assert "keyValue" not in text
    assert "refused the request" in text


async def test_compute_stats_samples_when_collection_exceeds_sample_above(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["metrics"].insert_many(
        [{"value": i * 10} for i in range(12)]
    )
    await init_on(scratch_db, MetricsRow)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models={"metrics": MetricsRow},
    )
    sampled = await compute_stats(
        service, "metrics", "value", sample_above=5, sample_size=3
    )
    assert sampled["sampled"] is True
    assert sampled["sample_size"] == 3
    assert sampled["total"] == 3
    assert sampled["present"] == 3
    assert sampled["spread"] is not None

    unsampled = await compute_stats(
        service, "metrics", "value", sample_above=12, sample_size=3
    )
    assert unsampled["sampled"] is False
    assert unsampled["total"] == 12
    assert unsampled["present"] == 12
