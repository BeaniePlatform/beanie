"""Feature tests for the export file (formulas, long strings), the query it asks, and the form that keeps columns."""

from __future__ import annotations

import csv
import datetime as dt
import html
import io
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin import AdminConfig, ModelAdmin
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import shown_text
from tests.support.database import init_on

pytestmark = pytest.mark.feature

LONG = "x" * 5000
EDGE = 2000


class Remark(Document):
    title: str
    body: str
    pages: int | None = None

    class Settings:
        name = "ex_remarks"


class SoftEntry(Document):
    text: str

    class Settings:
        use_soft_delete = True
        name = "ex_soft_entries"


class Article(Document):
    title: str
    body: str

    class Settings:
        name = "ex_articles"
        indexes = ["title"]


class ArticleAdmin(ModelAdmin):
    search_fields = ["title"]


class OrderedArticleAdmin(ModelAdmin):
    search_fields = ["title"]
    ordering = ["title"]


class ExOrdersRow(Document):
    name: str
    qty: int
    note: str

    class Settings:
        name = "ex_orders"


class Inner(BaseModel):
    a: str


class ExSheetsRow(Document):
    label: str
    text: Any | Inner
    formula: str = Field(alias="=x")

    class Settings:
        name = "ex_sheets"


MODELS: tuple[type[Document], ...] = (
    Article,
    Remark,
    SoftEntry,
    ExOrdersRow,
    ExSheetsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def export_link(page: str, kind: str) -> str:
    """The address of an export button of a page, as the browser follows it."""
    found = re.findall(r'href="([^"]*/export\?[^"]*)"', page)
    wanted = [html.unescape(h) for h in found if f"format={kind}" in h]
    assert wanted, f"no {kind} export link on the page"
    return wanted[0]


# ------------------------------------------------------------------ formulas

CELLS: dict[str, Any] = {
    "equals": "=1+1",
    "plus": "+1+1",
    "minus": "-2+3",
    "at": "@SUM(A1:A2)",
    "minus text": "-5",
    "quoted": "'=1+1",
    "inner": {"a": "=1+1"},
    "list": ["=1+1"],
    "native int": -5,
    "native float": -1.5,
    "middle minus": "a-b",
    "middle equals": "x=1",
    "middle plus": "1+1",
    "middle at": "me@home",
    "empty": "",
    "none": None,
    "plain": "hello",
}
PREFIXED = {
    "equals": "'=1+1",
    "plus": "'+1+1",
    "minus": "'-2+3",
    "at": "'@SUM(A1:A2)",
    "minus text": "'-5",
}


@pytest.fixture
async def sheets(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["ex_sheets"].insert_many(
        [{"label": k, "text": v, "=x": "v"} for k, v in CELLS.items()]
    )
    return await make_client(AdminConfig(key=KEY))


async def sheet_cells(client: AdminClient, *cols: str) -> dict[str, list[str]]:
    reply = await client.get(
        "/c/ex_sheets/export",
        params={"format": "csv", "cols": ["label", *cols]},
    )
    assert reply.status_code == 200
    return {row[0]: row[1:] for row in csv_rows(reply.text)[1:]}


@pytest.mark.parametrize("label, expected", sorted(PREFIXED.items()))
async def test_a_csv_text_that_starts_like_a_formula_gets_a_quote_in_front(
    sheets: AdminClient, label: str, expected: str
) -> None:
    assert (await sheet_cells(sheets, "text"))[label] == [expected]


async def test_a_formula_inside_an_embedded_document_cell_is_quoted(
    sheets: AdminClient,
) -> None:
    assert (await sheet_cells(sheets, "text.a"))["inner"] == ["'=1+1"]


@pytest.mark.parametrize(
    "label, expected",
    [
        ("native int", "-5"),
        ("native float", "-1.5"),
        ("middle minus", "a-b"),
        ("middle equals", "x=1"),
        ("middle plus", "1+1"),
        ("middle at", "me@home"),
        ("empty", ""),
        ("none", "null"),
        ("plain", "hello"),
        ("quoted", "'=1+1"),
    ],
)
async def test_a_csv_value_that_is_not_text_with_a_leading_sign_stays_as_it_is(
    sheets: AdminClient, label: str, expected: str
) -> None:
    assert (await sheet_cells(sheets, "text"))[label] == [expected]


async def test_a_list_cell_is_written_as_json_text_and_not_quoted(
    sheets: AdminClient,
) -> None:
    (cell,) = (await sheet_cells(sheets, "text"))["list"]
    assert json.loads(cell) == ["=1+1"]
    assert not cell.startswith("'")


async def test_a_column_name_that_starts_like_a_formula_is_quoted_too(
    sheets: AdminClient,
) -> None:
    reply = await sheets.get(
        "/c/ex_sheets/export",
        params={"format": "csv", "cols": ["label", "=x"]},
    )
    assert csv_rows(reply.text)[0] == ["label", "'=x"]


async def test_the_json_export_keeps_the_formula_text_unchanged(
    sheets: AdminClient,
) -> None:
    reply = await sheets.get("/c/ex_sheets/export", params={"format": "json"})
    texts = {d["label"]: d["text"] for d in json.loads(reply.text)}
    assert texts["equals"] == "=1+1"
    assert texts["minus text"] == "-5"
    assert texts["quoted"] == "'=1+1"


# ------------------------------------------------------------- long strings


@pytest.fixture
async def remarks(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await init_on(scratch_db, Remark)
    await scratch_db["ex_remarks"].insert_many(
        [
            {
                "title": "long",
                "body": LONG,
                "meta": {"note": LONG},
                "tags": [LONG],
            },
            {"title": "edge", "body": "a" * EDGE},
            {"title": "over", "body": "b" * (EDGE + 1)},
            {"title": "number", "body": "short", "pages": 7},
        ]
    )
    return await make_client(AdminConfig(key=KEY), models=[Remark])


async def remark_bodies(client: AdminClient, fmt: str) -> dict[str, str]:
    reply = await client.get("/c/ex_remarks/export", params={"format": fmt})
    assert reply.status_code == 200
    if fmt == "json":
        return {d["title"]: d["body"] for d in json.loads(reply.text)}
    rows = csv_rows(reply.text)
    assert rows[0][:2] == ["_id", "title"]
    return {r[1]: r[rows[0].index("body")] for r in rows[1:]}


@pytest.mark.parametrize("fmt", ["json", "csv"])
async def test_an_export_holds_a_long_string_whole(
    remarks: AdminClient, fmt: str
) -> None:
    assert (await remark_bodies(remarks, fmt))["long"] == LONG


@pytest.mark.parametrize("fmt", ["json", "csv"])
async def test_an_export_holds_strings_at_and_above_the_screen_limit_whole(
    remarks: AdminClient, fmt: str
) -> None:
    bodies = await remark_bodies(remarks, fmt)
    assert bodies["edge"] == "a" * EDGE
    assert bodies["over"] == "b" * (EDGE + 1)


async def test_the_json_export_holds_long_strings_inside_documents_and_lists(
    remarks: AdminClient,
) -> None:
    reply = await remarks.get(
        "/c/ex_remarks/export", params={"format": "json"}
    )
    long = next(d for d in json.loads(reply.text) if d["title"] == "long")
    assert long["meta"]["note"] == LONG
    assert long["tags"] == [LONG]


async def test_the_csv_export_keeps_its_header_and_the_cells_that_are_not_text(
    remarks: AdminClient,
) -> None:
    reply = await remarks.get(
        "/c/ex_remarks/export",
        params={"format": "csv", "cols": ["title", "body", "pages"]},
    )
    rows = csv_rows(reply.text)
    assert rows[0] == ["title", "body", "pages"]
    assert ["number", "short", "7"] in rows
    assert ["long", LONG, "null"] in rows


async def test_a_whole_export_does_not_claim_to_be_cut(
    remarks: AdminClient,
) -> None:
    reply = await remarks.get(
        "/c/ex_remarks/export", params={"format": "json"}
    )
    assert reply.headers["x-export-truncated"] == "false"


async def test_the_screen_shows_the_limit_whole_and_shortens_above_it(
    remarks: AdminClient,
) -> None:
    page = shown_text(
        (await remarks.get("/c/ex_remarks?view=json&size=20")).text
    )
    assert "a" * EDGE in page
    assert "b" * (EDGE + 1) not in page
    assert "x" * (EDGE + 1) not in page
    assert "shortened" in page


# ---------------------------------------- export and plan ask what the list asks


@pytest.fixture
async def soft_entries(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await init_on(scratch_db, SoftEntry)
    gone = dt.datetime(2026, 11, 20, 14, 2)
    await scratch_db["ex_soft_entries"].insert_many(
        [
            {"text": "entry b", "_deleted_at": None},
            {"text": "entry a", "_deleted_at": None},
            {"text": "entry d", "_deleted_at": gone},
            {"text": "entry c", "_deleted_at": gone},
            {"text": "other", "_deleted_at": gone},
        ]
    )
    return await make_client(AdminConfig(key=KEY), models=[SoftEntry])


async def texts_of_export(
    client: AdminClient, address: str, kind: str
) -> list[str]:
    page = (await client.get(address)).text
    reply = await client.get(export_link(page, kind))
    assert reply.status_code == 200
    if kind == "json":
        return [d["text"] for d in json.loads(reply.text)]
    rows = csv_rows(reply.text)
    return [r[rows[0].index("text")] for r in rows[1:]]


@pytest.mark.parametrize("kind", ["json", "csv"])
async def test_the_export_of_a_list_that_shows_deleted_ones_holds_them(
    soft_entries: AdminClient, kind: str
) -> None:
    got = await texts_of_export(
        soft_entries, "/c/ex_soft_entries?deleted=1", kind
    )
    assert sorted(got) == [
        "entry a",
        "entry b",
        "entry c",
        "entry d",
        "other",
    ]


@pytest.mark.parametrize("kind", ["json", "csv"])
async def test_the_export_of_a_list_without_deleted_ones_leaves_them_out(
    soft_entries: AdminClient, kind: str
) -> None:
    got = await texts_of_export(soft_entries, "/c/ex_soft_entries", kind)
    assert sorted(got) == ["entry a", "entry b"]


async def test_the_export_carries_the_condition_and_the_order_of_a_deleted_list(
    soft_entries: AdminClient,
) -> None:
    got = await texts_of_export(
        soft_entries,
        "/c/ex_soft_entries?deleted=1&f=text|contains|entry&sort=-text",
        "json",
    )
    assert got == ["entry d", "entry c", "entry b", "entry a"]


@pytest.fixture
async def articles(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> Callable[..., Any]:
    await init_on(scratch_db, Article)
    await scratch_db["ex_articles"].insert_many(
        [
            {"title": f"title {i}", "body": f"body {i} " + "z" * 50}
            for i in range(3000)
        ]
    )

    async def start(admin: type[ModelAdmin]) -> AdminClient:
        client: AdminClient = await make_client(
            AdminConfig(key=KEY), models=[Article], registry={Article: admin}
        )
        return client

    return start


async def test_the_export_of_a_searched_list_holds_the_found_ones_only(
    articles: Callable[..., Any],
) -> None:
    client = await articles(ArticleAdmin)
    page = (await client.get("/c/ex_articles?q=title 2999")).text
    reply = await client.get(export_link(page, "json"))
    assert [d["title"] for d in json.loads(reply.text)] == ["title 2999"]


async def test_list_and_export_clean_the_search_text_the_same_way(
    articles: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    wanted = "T" * 196 + "end"
    await scratch_db["ex_articles"].insert_many(
        [
            {"title": wanted, "body": "b"},
            {"title": "T" * 196 + "xyz", "body": "b"},
        ]
    )
    client = await articles(ArticleAdmin)
    ask = {"q": "     " + wanted}
    page = await client.get("/c/ex_articles", params=ask)
    assert "T" * 196 + "xyz" not in page.text
    reply = await client.get(
        "/c/ex_articles/export", params={"format": "json", **ask}
    )
    assert [d["title"] for d in json.loads(reply.text)] == [wanted]


async def test_the_plan_of_a_searched_list_names_the_index_the_search_uses(
    articles: Callable[..., Any],
) -> None:
    client = await articles(ArticleAdmin)
    page = (await client.get("/c/ex_articles?q=title 29")).text
    plan_href = html.unescape(
        re.findall(r'hx-get="([^"]*/plan[^"]*)"', page)[0]
    )
    searched = (await client.get(plan_href)).text
    assert "title_1" in searched
    assert "reads the whole collection" not in searched


async def test_the_plan_of_a_condition_names_the_same_index(
    articles: Callable[..., Any],
) -> None:
    client = await articles(ArticleAdmin)
    plan = (
        await client.get(
            "/c/ex_articles/plan", params={"f": "title|is|title 7"}
        )
    ).text
    assert "title_1" in plan


async def test_the_plan_of_a_plain_list_reads_the_whole_collection(
    articles: Callable[..., Any],
) -> None:
    client = await articles(ArticleAdmin)
    plan = (await client.get("/c/ex_articles/plan")).text
    assert "reads the whole collection" in plan


async def test_the_plan_follows_the_default_order_of_the_model(
    articles: Callable[..., Any],
) -> None:
    client = await articles(OrderedArticleAdmin)
    plan = (await client.get("/c/ex_articles/plan")).text
    assert "title_1" in plan


# --------------------------------------- the form keeps the chosen columns


@pytest.fixture
async def orders(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["ex_orders"].insert_many(
        [
            {"name": "a", "qty": 1, "note": "n"},
            {"name": "b", "qty": 2, "note": "m"},
        ]
    )
    return await make_client()


def query_of(location: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(location).query)


def heads_of(page: str) -> list[str]:
    table = page.split("<thead>")[1].split("</thead>")[0]
    return [
        re.sub(r"<[^>]+>", "", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", table, re.S)
        if "pick-all" not in h and "visually-hidden" not in h
    ]


CONDITION = [("field", "qty"), ("op", "is"), ("value", "1")]


async def test_the_condition_form_keeps_the_chosen_columns(
    orders: AdminClient,
) -> None:
    reply = await orders.get(
        "/c/ex_orders",
        params=[
            ("view", "table"),
            ("cols", "name"),
            ("cols", "qty"),
            *CONDITION,
        ],
    )
    assert reply.status_code == 303
    query = query_of(reply.headers["location"])
    assert query["cols"] == ["name", "qty"]
    assert query["f"] == ["qty|is|1"]
    assert query["view"] == ["table"]


async def test_the_page_after_the_condition_form_shows_only_the_chosen_columns(
    orders: AdminClient,
) -> None:
    reply = await orders.get(
        "/c/ex_orders",
        params=[
            ("view", "table"),
            ("cols", "name"),
            ("cols", "qty"),
            *CONDITION,
        ],
    )
    page = await orders.get(reply.headers["location"])
    assert heads_of(page.text) == ["name", "qty"]


async def test_the_condition_form_does_not_invent_columns(
    orders: AdminClient,
) -> None:
    reply = await orders.get(
        "/c/ex_orders", params=[("view", "table"), *CONDITION]
    )
    assert reply.status_code == 303
    assert "cols" not in query_of(reply.headers["location"])


async def test_the_sort_form_keeps_the_chosen_columns(
    orders: AdminClient,
) -> None:
    reply = await orders.get(
        "/c/ex_orders",
        params=[
            ("view", "table"),
            ("cols", "name"),
            ("sort_field", "qty"),
            ("sort_dir", "desc"),
        ],
    )
    assert reply.status_code == 303
    query = query_of(reply.headers["location"])
    assert query["cols"] == ["name"]
    assert query["sort"] == ["-qty"]


async def test_the_sort_form_does_not_invent_columns(
    orders: AdminClient,
) -> None:
    reply = await orders.get(
        "/c/ex_orders",
        params=[("view", "table"), ("sort_field", "qty"), ("sort_dir", "asc")],
    )
    assert "cols" not in query_of(reply.headers["location"])


async def test_a_condition_then_a_sort_keep_the_columns_through_both_forms(
    orders: AdminClient,
) -> None:
    first = await orders.get(
        "/c/ex_orders",
        params=[
            ("view", "table"),
            ("cols", "name"),
            ("cols", "qty"),
            *CONDITION,
        ],
    )
    second = await orders.get(
        first.headers["location"] + "&sort_field=name&sort_dir=desc"
    )
    assert second.status_code == 303
    query = query_of(second.headers["location"])
    assert query["cols"] == ["name", "qty"]
    assert query["f"] == ["qty|is|1"]
    assert query["sort"] == ["-name"]
