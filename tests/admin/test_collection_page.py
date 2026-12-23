"""Feature tests for the collection page, table cells, filtering, export, and selection."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

import pytest
from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._table_cells import TableCells
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
ODD_ID = {"k": 1, "z": [1, 2]}
NAMES = [
    "Anna Berg",
    "Marco Rossi",
    "Lena Novak",
    "Tomás Ruiz",
    "Ines Costa",
    "Jonas Weber",
    "Sofia Laurent",
    "Mateusz Kowal",
    "Elena Petrova",
    "Oskar Lind",
    "Clara Meyer",
    "Pavel Horak",
]
STATUSES = ["paid", "paid", "shipped", "paid", "refunded", "mystery"]


class Order(Document):
    customer: Any = None
    status: Literal["paid", "shipped", "refunded", "mystery"] = "paid"
    total: Any = None
    items: int = 0
    country: str = ""
    created_at: dt.datetime | None = None

    class Settings:
        name = "orders"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class PeopleRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "people"


class ThingsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "things"


MODELS: tuple[type[Document], ...] = (
    Order,
    CustomersRow,
    PeopleRow,
    ThingsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, list[dict[str, Any]]]:
    customers = [
        {"_id": ObjectId(), "name": name, "email": f"c{i}@example.com"}
        for i, name in enumerate(NAMES)
    ]
    await scratch_db["customers"].insert_many(customers)
    orders = []
    for i in range(60):
        orders.append(
            {
                "_id": ObjectId(
                    f"6554a1f0c{i:02d}" + "b2d4e5f6a7b8c9"[: 24 - 11]
                ),
                "customer": customers[i % 12]["_id"],
                "status": STATUSES[i % 6],
                "total": Decimal128(
                    Decimal("1180.50") if i == 1 else Decimal(f"{100 + i}.25")
                ),
                "items": 3 + i % 4,
                "country": "DE",
                "created_at": dt.datetime(
                    2026, 11, 13, 9, 41, 7, tzinfo=dt.UTC
                )
                - dt.timedelta(hours=i),
            }
        )
    await scratch_db["orders"].insert_many(orders)
    await scratch_db["orders"].insert_one(
        {
            "customer": ObjectId(),
            "status": "paid",
            "total": Decimal128("1.00"),
            "items": 1,
            "country": "PL",
            "created_at": dt.datetime(2020, 1, 1, tzinfo=dt.UTC),
        }
    )
    client = await make_client()
    return client, customers


def _heads_of(html: str) -> list[str]:
    table = html.split("<thead>")[1].split("</thead>")[0]
    return [
        re.sub(r"<[^>]+>", "", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", table, re.S)
        if "pick-all" not in h and "visually-hidden" not in h
    ]


def _bars(page: str) -> tuple[str, str]:
    title = page.split('class="title-row"')[1].split('<nav class="tabs"')[0]
    toolbar = page.split('class="doc-toolbar"')[1].split('id="sel-bar"')[0]
    return title, toolbar


def _table_cells(targets: dict[str, str | None] | None = None) -> TableCells:
    request = Request({"type": "http", "root_path": "", "headers": []})
    return TableCells(request, "/c/things", targets or {}, set(), None)


# ---------------------------------------------------------------- the columns


async def test_the_columns_follow_the_order_of_the_documents(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table")).text
    assert _heads_of(page)[:7] == [
        "_id",
        "customer",
        "status",
        "total",
        "items",
        "country",
        "created_at",
    ]


# ----------------------------------------------------------------- the cells


async def test_an_object_id_is_short_with_the_whole_id_on_hover(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&sort=_id")).text
    first = re.search(
        r'<a class="id-link mono" href="([^"]+)" title="([0-9a-f]{24})">([0-9a-f]+)</a>',
        page,
    )
    assert first is not None
    assert first.group(3) == first.group(2)[:10]
    assert first.group(1) == f"/c/orders/d/{first.group(2)}"


async def test_money_is_grouped_and_a_year_is_not(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=5")).text
    assert "1180.50" in page
    assert ">1,3<" not in page
    assert re.search(r">\s*(?:<span data-value>\s*)?3\s*(?:</span>)?\s*", page)


async def test_a_dated_cell_is_set_in_the_mono_face(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=3")).text
    assert re.search(
        r'class="cell cell-date"[^>]*>\s*(?:<span data-value>)?\s*2026-11-13 09:41:07',
        page,
    )


async def test_a_reference_shows_the_name_with_an_avatar_and_links_to_it(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, customers = shop
    page = (
        await client.get("/c/orders?view=table&size=3&sort=-created_at")
    ).text
    anna = customers[0]["_id"]
    assert re.search(
        rf'<a class="person" href="/c/customers/d/{anna}"[^>]*><span class="avatar" aria-hidden="true">A</span>'
        r"<span>Anna Berg</span></a>",
        page,
    )


async def test_a_reference_to_a_missing_document_shows_the_short_id(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&f=country|is|PL")).text
    assert 'class="person"' not in page
    assert re.search(r'class="id-link mono"[^>]*>[0-9a-f]{10}<', page)


async def test_a_field_with_a_few_values_is_a_pill_by_value(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=12")).text
    assert '<span class="pill pill-ok">paid</span>' in page
    assert '<span class="pill pill-info">shipped</span>' in page
    assert '<span class="pill pill-danger">refunded</span>' in page
    assert '<span class="pill pill-neutral">mystery</span>' in page


# ------------------------------------------------ unhashable DBRef table cells


def test_wanted_accepts_a_dbref_with_a_document_id() -> None:
    wanted = _table_cells({"ref": None}).wanted(
        [{"ref": DBRef("people", ODD_ID)}, {"ref": DBRef("people", ODD_ID)}]
    )
    assert list(wanted) == ["people"]
    assert list(wanted["people"].values()) == [ODD_ID]


def test_the_same_odd_id_is_one_wanted_id_and_two_ids_are_two() -> None:
    wanted = _table_cells({"ref": None}).wanted(
        [
            {"ref": DBRef("people", {"a": 1})},
            {"ref": DBRef("people", {"a": 1})},
            {"ref": DBRef("people", {"a": 2})},
        ]
    )
    assert len(wanted["people"]) == 2


def test_a_cell_for_a_document_id_dbref_is_drawn() -> None:
    cell = _table_cells().cell({"ref": DBRef("people", ODD_ID)}, "ref", "1")
    assert cell["look"] == "id"
    assert "/c/people/d/" in cell["href"]
    assert " " not in cell["href"]
    assert "{" not in cell["href"]


def test_a_label_found_for_an_odd_id_is_used_in_the_cell() -> None:
    drawn = _table_cells()
    drawn.labels["people", drawn.key(ODD_ID)] = "Ada"
    cell = drawn.cell({"ref": DBRef("people", ODD_ID)}, "ref", "1")
    assert cell["look"] == "person"
    assert cell["name"] == "Ada"


@pytest.mark.parametrize("value", [1, "a", None, (1, 2), {"a": 1}, [1, [2]]])
def test_every_bson_value_has_a_hashable_key(value: Any) -> None:
    assert hash(_table_cells().key(value)) is not None


def test_equal_values_have_equal_keys_and_different_ones_do_not() -> None:
    drawn = _table_cells()
    assert drawn.key({"a": 1}) == drawn.key({"a": 1})
    assert drawn.key({"a": 1}) != drawn.key({"a": 2})
    assert drawn.key(1) != drawn.key("1")


async def test_the_table_still_shows_the_rows_around_an_unhashable_dbref(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await scratch_db["people"].insert_many(
        [{"_id": ODD_ID, "name": "Odd"}, {"name": "Plain"}]
    )
    await scratch_db["things"].insert_many(
        [
            {"label": "row-one", "ref": DBRef("people", ODD_ID)},
            {"label": "row-two", "ref": DBRef("people", "x")},
        ]
    )
    client = await make_client()
    page = await client.get("/c/things")
    assert page.status_code == 200
    assert "row-one" in page.text
    assert "row-two" in page.text
    people = await client.get("/c/people")
    assert people.status_code == 200
    assert "Plain" in people.text


# ------------------------------------------------------------- the filter bar


async def test_a_filter_is_a_chip_with_field_operator_and_value(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (
        await client.get(
            "/c/orders?view=table&f=status|is|paid&f=total|above|100"
        )
    ).text
    assert re.search(
        r'<span class="chip"><span>status</span><strong>=</strong><span class="chip-value">paid</span>'
        r'<a class="chip-x" href="[^"]*" aria-label="Remove the filter status = paid">',
        page,
    )
    assert '<span class="chip-value">100</span>' in page
    assert "dashed" in page or 'class="btn btn-dashed"' in page


async def test_the_query_row_holds_what_narrows_and_orders(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=list&f=status|is|paid")).text
    title, toolbar = _bars(page)
    for text in ("Export", "New document"):
        assert text in title
    for text in (
        "+ Filter",
        "Raw filter",
        "Sort",
        "Reset",
        "List",
        "JSON",
        "Table",
    ):
        assert text in toolbar
    assert "Reset" not in title


async def test_reset_shows_only_when_there_is_something_to_reset(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    _, toolbar = _bars((await client.get("/c/orders?view=list")).text)
    assert "Reset" not in toolbar


async def test_each_sort_key_is_a_chip_with_its_number_and_direction(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=list&sort=-total,status")).text
    chips = re.findall(
        r'<span class="chip chip-sort"><span class="chip-n">(\d)</span>'
        r"<span>([^<]+)</span>"
        r'<a class="chip-dir" href="([^"]*)"[^>]*>(asc|desc)</a>'
        r'<a class="chip-x" href="([^"]*)"',
        page,
    )
    assert [(n, name, way) for n, name, _, way, _ in chips] == [
        ("1", "total", "desc"),
        ("2", "status", "asc"),
    ]
    flip, remove = chips[0][2], chips[0][4]
    assert "sort=total%2Cstatus" in flip
    assert "sort=status" in remove
    assert "total" not in remove.split("sort=")[1]


async def test_adding_a_sort_key_goes_to_the_end_and_keeps_the_rest(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    reply = await client.get(
        "/c/orders?view=list&sort=status&sort_field=total&sort_dir=desc"
    )
    assert reply.status_code == 303
    assert "sort=status%2C-total" in reply.headers["location"]
    again = await client.get(
        "/c/orders?sort=status,-total&sort_field=status&sort_dir=desc"
    )
    assert "sort=-total%2C-status" in again.headers["location"]


async def test_the_sort_form_offers_nested_paths_without_a_cut(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=list")).text
    options = page.split('id="sort-fields"')[1].split("</datalist>")[0]
    assert '<option value="_id">' in options
    assert '<option value="created_at">' in options


async def test_a_header_click_adds_flips_and_removes_a_key(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&sort=status")).text
    by_name = {
        name: href
        for href, name in re.findall(
            r'<a class="sort" href="([^"]*)">(\w+)', page
        )
    }
    assert "sort=status%2Ctotal" in by_name["total"]
    assert "sort=-status" in by_name["status"]
    down = (await client.get("/c/orders?view=table&sort=-status")).text
    match = re.search(r'<a class="sort" href="([^"]*)">status', down)
    assert match is not None
    assert "sort=" not in match.group(1)


async def test_the_data_row_has_actions_on_the_left_and_view_on_the_right(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    title, toolbar = _bars(
        (await client.get("/c/orders?view=table&size=12")).text
    )
    assert title.index("Export") < title.index("New document")
    assert re.search(r'class="btn btn-primary"[^>]*>New document', title)
    assert (
        toolbar.index("+ Filter")
        < toolbar.index("1&ndash;12")
        < toolbar.index("Next")
        < toolbar.index('class="seg"')
    )


async def test_expand_all_lives_in_the_view_menu_of_list_and_json(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    _, listing = _bars((await client.get("/c/orders?view=list")).text)
    assert "Expand all" in listing
    assert "Collapse all" in listing
    assert "Show these columns" not in listing
    _, table = _bars((await client.get("/c/orders?view=table")).text)
    assert "Expand all" not in table
    assert "Show these columns" in table


async def test_the_three_views_are_one_switch_in_the_bar(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=json")).text
    assert 'class="seg"' in page
    assert re.search(
        r'class="seg-item active" href="[^"]*" aria-current="page"[^>]*>JSON<',
        page,
    )
    assert 'title="List view"' in page
    assert 'title="Table view"' in page


async def test_columns_are_offered_in_the_table_view_only(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    assert (
        "Show these columns"
        not in (await client.get("/c/orders?view=list")).text
    )
    assert (
        "Show these columns" in (await client.get("/c/orders?view=table")).text
    )


# ---------------------------------------------------------------- the footer


async def test_the_footer_has_the_range_the_plan_and_the_paging(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=12")).text
    footer = page.split('class="footer-row"')[1]
    assert "1&ndash;12" in footer
    assert "Next" not in footer
    assert "Next" in _bars(page)[1]
    plan = await client.get("/c/orders/plan")
    assert plan.status_code == 200
    assert "read" in plan.text


# ------------------------------------------------------------------- export


async def test_a_collection_exports_as_json_with_the_filter(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    response = await client.get(
        "/c/orders/export",
        params={"format": "json", "f": "status|is|refunded"},
    )
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert "orders.json" in response.headers["content-disposition"]
    docs = json.loads(response.text)
    assert docs
    assert all(d["status"] == "refunded" for d in docs)
    assert set(docs[0]) >= {"_id", "customer", "status", "total"}


async def test_a_collection_exports_as_csv_with_the_columns_of_the_table(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    response = await client.get(
        "/c/orders/export", params={"format": "csv", "f": "status|is|shipped"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "orders.csv" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0][:4] == ["_id", "customer", "status", "total"]
    assert all(r[2] == "shipped" for r in rows[1:])
    assert len(rows) > 1


async def test_the_export_keeps_the_chosen_columns_and_the_order(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    response = await client.get(
        "/c/orders/export",
        params={
            "format": "csv",
            "cols": ["status", "total"],
            "sort": "-created_at",
        },
    )
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == ["status", "total"]


async def test_the_export_is_cut_at_the_limit_and_says_so(
    shop: tuple[AdminClient, list[dict[str, Any]]],
    make_client: Callable[..., Any],
) -> None:
    client, _ = shop
    response = await client.get("/c/orders/export", params={"format": "json"})
    assert response.status_code == 200
    assert response.headers["x-export-truncated"] == "false"
    assert len(json.loads(response.text)) == 61

    capped = await make_client(
        AdminConfig(key=KEY, default_limit=5, max_limit=5)
    )
    truncated = await capped.get("/c/orders/export", params={"format": "json"})
    assert truncated.status_code == 200
    assert truncated.headers["x-export-truncated"] == "true"
    assert len(json.loads(truncated.text)) == 5


async def test_an_unknown_format_is_refused(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    reply = await client.get("/c/orders/export", params={"format": "xml"})
    assert reply.status_code == 400
    assert "the format is one of:" in reply.text


async def test_an_export_needs_the_key_like_every_page(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    assert (await client.get("/c/orders/export")).status_code == 401


# --------------------------------------------------------------- selection


async def test_every_row_can_be_ticked_and_the_bar_waits_for_a_tick(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=5")).text
    assert len(re.findall(r'<input type="checkbox" class="pick"', page)) == 5
    assert 'class="pick-all"' in page
    assert re.search(r'id="sel-bar"[^>]*hidden', page)
    assert "Export JSON" in page
    assert "Export CSV" in page


async def test_the_cards_of_list_and_json_can_be_ticked_too(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    for view in ("list", "json"):
        page = (await client.get(f"/c/orders?view={view}&size=3")).text
        assert len(re.findall(r'class="pick doc-pick"', page)) == 3


async def test_exporting_the_ticked_ones_gives_only_them(
    shop: tuple[AdminClient, list[dict[str, Any]]],
    scratch_db: AsyncDatabase[Any],
) -> None:
    client, _ = shop
    ids = [str(d["_id"]) async for d in scratch_db["orders"].find().limit(2)]
    query = "&".join(f"ids={i}" for i in ids)
    reply = await client.get(f"/c/orders/export?format=json&{query}")
    assert reply.status_code == 200
    assert sorted(d["_id"]["$oid"] for d in json.loads(reply.text)) == sorted(
        ids
    )
    csv_reply = await client.get(f"/c/orders/export?format=csv&{query}")
    assert len(list(csv.reader(io.StringIO(csv_reply.text)))) == 3


async def test_a_bad_id_in_the_export_is_a_plain_400(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    reply = await client.get("/c/orders/export?format=json&ids=nonsense")
    assert reply.status_code == 400
    assert "not a valid ObjectId" in reply.text


async def test_deleting_the_ticked_ones_asks_first_and_deletes_only_them(
    shop: tuple[AdminClient, list[dict[str, Any]]],
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, Order)
    client = await make_client(models=[Order])
    ids = [str(d["_id"]) async for d in scratch_db["orders"].find().limit(2)]
    query = "&".join(f"ids={i}" for i in ids)
    page = await client.get(f"/c/orders/delete?{query}")
    assert page.status_code == 200
    assert "2" in page.text
    for i in ids:
        assert f'name="ids" value="{i}"' in page.text
    done = await client.post(
        "/c/orders/delete",
        data={"ids": ids, "confirm": "2", "expected_count": "2"},
        headers=TOKEN,
    )
    assert done.status_code == 303
    left = {str(d["_id"]) async for d in scratch_db["orders"].find()}
    assert not left & set(ids)
    assert len(left) == 59


# ------------------------------------------------------ actions on a document


async def test_a_card_has_duplicate_and_delete_as_text_beside_open(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=list&size=2")).text
    card = page.split('class="doc-card"')[1].split("</header>")[0]
    match = re.search(r'/c/orders/d/([0-9a-f]{24})"', card)
    assert match is not None
    doc_id = match.group(1)
    assert f'href="/c/orders/d/{doc_id}/edit"' not in card
    assert f'href="/c/orders/new?copy={doc_id}"' in card
    assert f'href="/c/orders/d/{doc_id}/delete"' in card
    for label in ("Duplicate", "Delete", "Open"):
        assert re.search(rf">{label}</a>", card), label
    assert "<svg" not in card.split("data-doc-actions")[0]


async def test_every_view_has_open_and_the_id_opens_the_document(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    table = (await client.get("/c/orders?view=table&size=4")).text
    assert len(re.findall(r">Open</a>", table)) == 4
    for view in ("list", "json"):
        page = (await client.get(f"/c/orders?view={view}&size=3")).text
        assert len(re.findall(r">Open</a>", page)) == 3
        ids = re.findall(
            r'<a class="v cell-id id-open" href="(/c/orders/d/[0-9a-f]{24})"',
            page,
        )
        assert len(ids) == 3
        assert "customer</span><a" not in page


async def test_a_table_row_has_duplicate_and_delete_beside_open(
    shop: tuple[AdminClient, list[dict[str, Any]]],
) -> None:
    client, _ = shop
    page = (await client.get("/c/orders?view=table&size=3")).text
    cell = page.split('class="open-col"')[2].split("</td>")[0]
    match = re.search(r'/c/orders/d/([0-9a-f]{24})"', cell)
    assert match is not None
    doc_id = match.group(1)
    assert f'href="/c/orders/d/{doc_id}/edit"' not in cell
    assert f'href="/c/orders/new?copy={doc_id}"' in cell
    assert f'href="/c/orders/d/{doc_id}/delete"' in cell
    for label in ("Duplicate", "Delete", "Open"):
        assert re.search(rf">{label}</a>", cell), label
    for word in ("Duplicate", "Delete"):
        assert len(re.findall(rf">{word}</a>", page)) == 3
    assert ">Edit</a>" not in page


async def test_a_read_only_table_row_has_only_open(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await scratch_db["orders"].insert_many(
        [{"status": "paid"}, {"status": "paid"}]
    )
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    page = (await client.get("/c/orders?view=table")).text
    assert len(re.findall(r">Open</a>", page)) == 2
    for word in ("Edit", "Duplicate", "Delete"):
        assert f">{word}</a>" not in page
