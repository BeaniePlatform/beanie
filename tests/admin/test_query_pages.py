"""Feature tests for the admin query page: design, execution, explain, profiles, charts, and saved queries."""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Callable
from decimal import Decimal
from html import unescape
from typing import Any

import httpx2
import pytest
from bson import Decimal128
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin._query_pages import compact_pipeline, compact_query
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class AlphaRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "alpha"


class BetaRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "beta"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class EventsRow(Document):
    ms: int

    class Settings:
        name = "events"


class NotesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "notes"


class OrdersRow(Document):
    n: int
    status: str
    country: str
    total: Decimal

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    AlphaRow,
    BetaRow,
    CustomersRow,
    EventsRow,
    NotesRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
COUNT = {"collection": "orders", "pipeline": [{"$count": "n"}]}
COUNTRIES = ["DE", "DE", "DE", "FR", "FR", "IT"]
DESIGN_QUERY = {
    "collection": "orders",
    "pipeline": [
        {"$match": {"status": "paid"}},
        {
            "$group": {
                "_id": "$country",
                "revenue": {"$sum": "$total"},
                "orders": {"$sum": 1},
            }
        },
        {"$sort": {"revenue": -1}},
        {"$limit": 5},
    ],
}
BY_STATUS = [
    {"$group": {"_id": "$status", "total": {"$sum": "$total"}}},
    {"$sort": {"_id": 1}},
]


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["orders"].insert_many(
        [
            {
                "n": i,
                "status": "paid" if i % 3 else "shipped",
                "total": float(i * 10),
                "password": f"secret-{i}",
            }
            for i in range(30)
        ]
    )
    await scratch_db["orders"].create_index("status")
    return scratch_db


@pytest.fixture
async def design_shop(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["orders"].insert_many(
        [
            {
                "n": i,
                "status": ["paid", "paid", "shipped", "paid"][i % 4],
                "country": COUNTRIES[i % 6],
                "total": Decimal128(Decimal(f"{100 + i * 7}.50")),
            }
            for i in range(40)
        ]
    )
    await scratch_db["orders"].create_index("status")
    await scratch_db["customers"].insert_one({"name": "Anna"})
    return await make_client()


def body(response: httpx2.Response, status: int = 200) -> str:
    assert response.status_code == status, response.text[:400]
    return response.text


def run_query(
    client: AdminClient, query: dict[str, Any], **params: Any
) -> Any:
    return client.get(
        "/c/orders/query", params={"q": json.dumps(query), **params}
    )


async def query_page_text(
    client: AdminClient, query: dict[str, Any] | None = None, **params: Any
) -> str:
    if query is not None:
        params["q"] = json.dumps(query)
    return body(await client.get("/query", params=params))


def textarea(html: str) -> str:
    found = re.search(
        r'<textarea[^>]*name="q"[^>]*>(.*?)</textarea>', html, re.S
    )
    assert found is not None
    return html_lib.unescape(found.group(1))


async def server_has_percentiles(db: AsyncDatabase[Any]) -> bool:
    info = await db.command("buildInfo")
    return tuple(info["versionArray"][:3]) >= (7, 0)


# ---------------------------------------------------------------------- design


async def test_the_query_page_stands_on_its_own_with_a_title_row(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop)
    head = html.split('class="query-head"')[1].split('class="query-cards"')[0]
    assert "<h1" in head
    assert ">Query<" in head
    labels = re.findall(
        r'class="btn[^"]*"[^>]*>(Saved queries|Save as|Explain|Run)\b', head
    )
    assert labels == ["Saved queries", "Save as", "Explain", "Run"]
    assert ">Recipes" not in head
    assert 'class="tabs"' not in html


async def test_the_query_card_holds_the_text_and_starts_from_a_collection(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop, **{"from": "customers"})
    assert json.loads(textarea(html)) == {}
    assert (
        re.search(r'<option value="customers"[^>]*selected', html) is not None
    )


async def test_the_pipeline_as_it_runs_panel_is_removed(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop, DESIGN_QUERY.copy(), mode="plan")
    assert "Pipeline as it runs" not in html
    assert 'id="pipeline"' not in html
    first = await query_page_text(design_shop)
    assert "Pipeline as it runs" not in first


async def test_a_run_shows_the_status_line_and_the_answer_as_a_card(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop, DESIGN_QUERY)
    status = html.split('class="query-status"')[1].split("</div>")[0]
    assert "exact" in status
    assert "documents read through" in status
    assert "status_1" in status
    assert 'class="doc-list"' in html
    assert 'class="kv-root"' in html
    assert html.count('<article class="doc-card">') == 3

    table_html = await query_page_text(design_shop, DESIGN_QUERY, view="table")
    card = table_html.split('class="schema-card query-answer"')[1]
    head_match = re.search(r'<div class="schema-head[^"]*">(.*?)</div>', card)
    assert head_match is not None
    assert re.findall(r"<span>(\w+)</span>", head_match.group(1)) == [
        "_id",
        "revenue",
        "orders",
    ]
    assert len(re.findall(r'class="schema-row query-row', card)) == 3
    assert card.count('class="query-bar') == 3


async def test_the_profile_shows_the_values_of_the_filtered_field(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop, DESIGN_QUERY)
    card = html.split(">Values of status<")[1].split("</aside>")[0]
    assert "paid" in card
    assert "shipped" in card
    assert re.search(r"75\.0%", card)
    assert "40 documents" in card
    assert "change field" in html


async def test_the_profile_field_can_be_changed(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(design_shop, DESIGN_QUERY, profile="country")
    assert ">Values of country<" in html
    assert "DE" in html.split(">Values of country<")[1]


async def test_the_profile_shows_the_spread_of_the_summed_field(
    design_shop: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    html = await query_page_text(design_shop, DESIGN_QUERY)
    card = html.split(">Spread of total<")[1]
    flat = card.replace("<br>", "<").replace("\n", "")
    if await server_has_percentiles(scratch_db):
        labels = ("min", "median", "p90", "p99", "max")
        assert "need MongoDB 7.0" not in card
    else:
        labels = ("min", "average", "max")
        assert "need MongoDB 7.0" in card
    for label in labels:
        assert f">{label}<" in flat
    assert card.count('class="hist-bar') >= 5
    assert "documents" in card


async def test_a_collection_tab_still_opens_the_same_page_with_its_tabs(
    design_shop: AdminClient,
) -> None:
    html = body(await design_shop.get("/c/orders/query"))
    assert 'class="tabs"' in html
    assert "<textarea" in html
    assert "Pipeline as it runs" not in html
    assert json.loads(textarea(html)) == {}


async def test_the_page_runs_without_the_profile_when_nothing_fits(
    design_shop: AdminClient,
) -> None:
    html = await query_page_text(
        design_shop, {"collection": "customers", "pipeline": [{"$limit": 3}]}
    )
    assert ">Values of" not in html
    assert "Pick a field" in html


def test_a_pipeline_is_one_stage_to_a_line() -> None:
    text = compact_pipeline(
        [
            {"$match": {"status": "paid"}},
            {
                "$group": {
                    "_id": {"country": "$country"},
                    "revenue": {"$sum": "$total"},
                    "orders": {"$sum": 1},
                    "average_of_everything": {"$avg": "$total"},
                }
            },
            {"$limit": 5},
        ]
    )
    lines = text.split("\n")
    assert lines[0] == "["
    assert lines[1] == '  {"$match": {"status": "paid"}},'
    assert lines[2].startswith('  {"$group": {"_id"')
    assert lines[3].startswith('     "revenue"')
    assert lines[-2] == '  {"$limit": 5}'
    assert json.loads(text)[0] == {"$match": {"status": "paid"}}


def test_a_query_is_written_with_a_stage_to_a_line() -> None:
    text = compact_query(DESIGN_QUERY)
    assert text.startswith(
        '{\n  "collection": "orders",\n  "pipeline": [\n    {"$match"'
    )
    assert json.loads(text) == DESIGN_QUERY


async def test_the_spread_has_equal_width_bins_so_a_skew_shows(
    design_shop: AdminClient, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["events"].insert_many(
        [{"ms": 1} for _ in range(30)] + [{"ms": 100}]
    )
    html = await query_page_text(
        design_shop,
        {
            "collection": "events",
            "pipeline": [{"$group": {"_id": None, "s": {"$sum": "$ms"}}}],
        },
    )
    bars = [int(n) for n in re.findall(r'class="hist-bar hp-(\d+)"', html)]
    assert len(bars) == 10
    assert bars[0] == 100
    assert bars[-1] == 3
    assert sum(1 for b in bars if b == 0) >= 7


# ------------------------------------------------------------------- execution


async def test_the_page_starts_with_a_query_to_change(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(await client.get("/c/orders/query"))
    assert json.loads(textarea(html)) == {}
    assert "Pipeline as it runs" not in html
    assert 'name="mode" value="run"' in html
    assert 'name="mode" value="plan"' in html


async def test_a_query_runs_and_shows_rows_in_list_and_table_views(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    query = {
        "collection": "orders",
        "pipeline": [
            {"$match": {"status": "paid"}},
            {"$group": {"_id": "$status", "n": {"$sum": 1}}},
        ],
    }
    html = body(await run_query(client, query))
    assert 'class="doc-list"' in html
    assert ">20<" in html.replace(" ", "").replace("\n", "")
    assert "exact" in html
    assert "Pipeline as it runs" not in html
    assert "1 rows" in html

    table_html = body(await run_query(client, query, view="table"))
    head_match = re.search(
        r'<div class="schema-head[^"]*">(.*?)</div>', table_html
    )
    assert head_match is not None
    head = head_match.group(1)
    assert "<span>_id</span>" in head
    assert "<span>n</span>" in head
    assert ">20<" in table_html.replace(" ", "").replace("\n", "")


async def test_the_cost_says_how_the_data_is_read(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(
        await run_query(
            client,
            {
                "collection": "orders",
                "pipeline": [{"$match": {"status": "paid"}}],
            },
        )
    )
    assert "read through" in html
    assert "status_1" in html
    scan = body(
        await run_query(
            client,
            {"collection": "orders", "pipeline": [{"$match": {"n": 3}}]},
        )
    )
    assert "reads the whole collection" in scan


async def test_explain_shows_the_cost_without_running(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(await run_query(client, COUNT, mode="plan"))
    assert "only explained, not run" in html
    assert "Pipeline as it runs" not in html
    assert "rows" not in html.replace("rows=", "")


async def test_a_cut_answer_is_not_called_exact(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    query = {"collection": "orders", "pipeline": [{"$limit": 25}]}
    html = body(await run_query(client, query))
    assert "sampled or cut" in html
    assert "20 rows" in html


async def test_a_query_may_read_another_collection(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["customers"].insert_one({"name": "Anna"})
    client = await make_client()
    html = body(
        await client.get(
            "/c/orders/query",
            params={"q": json.dumps({"collection": "customers"})},
        )
    )
    assert "Anna" in html


@pytest.mark.parametrize(
    "text, expected",
    [
        ("{oops", "not valid JSON"),
        ("42", "a query is a JSON array"),
        ("[1, 2]", "pipeline[0]"),
        ('{"pipeline": []}', "needs 'collection'"),
        ('{"collection": "orders", "pipeline": [5]}', "pipeline[0]"),
        ('{"collection": "orders", "pipeline": [{"$fly": 1}]}', "$fly"),
        ('{"collection": "ghost"}', "ghost"),
    ],
)
async def test_a_bad_query_is_a_notice_with_the_reason(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    text: str,
    expected: str,
) -> None:
    client = await make_client()
    html = body(await client.get("/c/orders/query", params={"q": text}), 400)
    assert expected in unescape(html)
    assert "notice-danger" in html


async def test_the_policy_still_holds_for_a_write_stage(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    html = body(
        await run_query(
            client,
            {"collection": "orders", "pipeline": [{"$out": "stolen"}]},
        ),
        400,
    )
    assert "queries only read" in html
    assert "notice-danger" in html
    assert "stolen" not in await scratch_db.list_collection_names()


async def test_a_huge_query_is_refused(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    text = json.dumps({"collection": "orders", "pad": "x" * 30000})
    html = body(await client.get("/c/orders/query", params={"q": text}), 400)
    assert "too long" in html


async def test_results_are_escaped(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["notes"].insert_one({"text": "<script>alert(1)</script>"})
    client = await make_client()
    html = body(
        await client.get(
            "/c/notes/query",
            params={"q": json.dumps({"collection": "notes"})},
        )
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --------------------------------------------------------------- saved queries


async def test_a_query_can_be_saved_and_used_again(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    saved = await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps(COUNT), "name": "all_orders"},
        headers=TOKEN,
    )
    assert saved.status_code == 303
    assert "use=all_orders" in saved.headers["location"]
    page = body(await client.get(saved.headers["location"]))
    assert "all_orders" in page
    assert json.loads(textarea(page)) == COUNT
    assert ">30<" in page.replace(" ", "").replace("\n", "")


async def test_saved_queries_show_in_the_list_on_every_collection(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["customers"].insert_one({"n": 1})
    client = await make_client()
    await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps(COUNT), "name": "shared"},
        headers=TOKEN,
    )
    assert "shared" in body(await client.get("/c/customers/query"))


async def test_a_saved_query_can_be_deleted(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps(COUNT), "name": "tmpquery"},
        headers=TOKEN,
    )
    deleted = await client.post(
        "/c/orders/query/delete", data={"name": "tmpquery"}, headers=TOKEN
    )
    assert deleted.status_code == 303
    assert "tmpquery" not in body(await client.get("/c/orders/query"))
    again = await client.post(
        "/c/orders/query/delete", data={"name": "tmpquery"}, headers=TOKEN
    )
    assert again.status_code == 400
    assert "no saved query" in again.text


@pytest.mark.parametrize(
    "name, text, expected",
    [
        ("bad name!", json.dumps(COUNT), "not a usable name"),
        ("ok", "{oops", "not valid JSON"),
        ("ok", "42", "a query is a JSON array"),
        ("ok", "[1]", "pipeline[0]"),
        (
            "ok",
            json.dumps({"collection": "orders", "pipeline": [5]}),
            "pipeline[0]",
        ),
    ],
)
async def test_a_query_that_cannot_be_saved_says_why(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    name: str,
    text: str,
    expected: str,
) -> None:
    client = await make_client()
    response = await client.post(
        "/c/orders/query/save",
        data={"q": text, "name": name},
        headers=TOKEN,
    )
    assert response.status_code == 400
    assert expected in response.text
    assert textarea(response.text) == text


async def test_saving_and_deleting_need_the_token(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    save = await client.post(
        "/c/orders/query/save", data={"q": json.dumps(COUNT), "name": "x"}
    )
    assert save.status_code == 403
    delete = await client.post("/c/orders/query/delete", data={"name": "x"})
    assert delete.status_code == 403


async def test_an_unknown_saved_query_is_a_notice(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(await client.get("/c/orders/query?use=ghost"))
    assert "no saved query" in html


# ---------------------------------------------------------------------- charts


async def test_show_bars_draws_a_bar_per_row(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(
        await run_query(
            client,
            {
                "collection": "orders",
                "pipeline": BY_STATUS,
                "show": {"as": "bars", "x": "_id", "y": "total"},
            },
        )
    )
    figure = html[html.index('data-beanie-chart="bar"') :]
    assert figure.count('class="bc-bar"') == 2
    assert "paid" in figure
    assert "shipped" in figure


async def test_show_line_draws_a_line_with_its_values(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(
        await run_query(
            client,
            {
                "collection": "orders",
                "pipeline": [
                    {"$sort": {"n": 1}},
                    {"$project": {"_id": 0, "n": 1, "total": 1}},
                ],
                "show": {"as": "line", "x": "n", "y": "total"},
            },
        )
    )
    assert 'data-beanie-chart="line"' in html


async def test_show_table_or_nothing_draws_no_chart(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    for show, marker in (
        (None, 'class="doc-list"'),
        ({"as": "table"}, 'class="schema-head'),
        ({"as": "documents"}, 'class="doc-list"'),
    ):
        query: dict[str, Any] = {"collection": "orders", "pipeline": BY_STATUS}
        if show:
            query["show"] = show
        html = body(await run_query(client, query))
        assert "data-beanie-chart" not in html
        assert marker in html


async def test_a_chart_that_cannot_be_drawn_says_why(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = body(
        await run_query(
            client,
            {
                "collection": "orders",
                "pipeline": BY_STATUS,
                "show": {"as": "bars", "x": "_id", "y": "missing"},
            },
        )
    )
    assert "data-beanie-chart" not in html
    assert "cannot be drawn" in html
    assert 'class="doc-list"' in html


async def test_the_query_page_without_a_collection_starts_on_the_first_one(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["beta"].insert_one({"n": 1})
    await scratch_db["alpha"].insert_one({"n": 1})
    client = await make_client()
    page = await query_page_text(client)
    assert re.search(r'<option value="alpha"[^>]*selected', page) is not None
    assert json.loads(textarea(page)) == {}


# --------------------------------------------------- pure MQL & view switcher


async def test_pure_mql_array_and_filter_object_run_on_collection_page(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    # 1. Pure MQL aggregation pipeline array
    agg_html = body(
        await client.get(
            "/c/orders/query",
            params={
                "q": json.dumps(
                    [
                        {"$match": {"status": "paid"}},
                        {"$count": "n"},
                    ]
                )
            },
        )
    )
    assert "exact" in agg_html
    assert ">20<" in agg_html.replace(" ", "").replace("\n", "")
    assert ">Values of status<" in agg_html

    # 2. Plain find filter object
    flt_html = body(
        await client.get(
            "/c/orders/query",
            params={"q": json.dumps({"status": "shipped"})},
        )
    )
    assert "read through" in flt_html
    assert "status_1" in flt_html
    assert "10 rows" in flt_html
    assert 'class="doc-list"' in flt_html
    assert ">Values of status<" in flt_html


async def test_pure_mql_runs_on_home_query_page_with_collection_select(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["customers"].insert_one({"name": "Ada"})
    client = await make_client()
    html = body(
        await client.get(
            "/query",
            params={
                "from": "orders",
                "q": json.dumps([{"$match": {"status": "shipped"}}]),
            },
        )
    )
    assert re.search(r'<option value="orders"[^>]*selected', html) is not None
    assert "10 rows" in html

    flt_html = body(
        await client.get(
            "/query",
            params={"from": "customers", "q": json.dumps({"name": "Ada"})},
        )
    )
    assert (
        re.search(r'<option value="customers"[^>]*selected', flt_html)
        is not None
    )
    assert "Ada" in flt_html


async def test_pure_mql_can_be_saved_from_collection_and_home_pages(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    saved_col = await client.post(
        "/c/orders/query/save",
        data={"q": json.dumps([{"$count": "n"}]), "name": "pure_col"},
        headers=TOKEN,
    )
    assert saved_col.status_code == 303
    assert "use=pure_col" in saved_col.headers["location"]

    saved_home = await client.post(
        "/query/save",
        data={
            "from": "orders",
            "q": json.dumps({"status": "paid"}),
            "name": "pure_home",
        },
        headers=TOKEN,
    )
    assert saved_home.status_code == 303
    assert "use=pure_home" in saved_home.headers["location"]


async def test_query_results_view_switcher_defaults_to_list_and_preserves_choice(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    mql = json.dumps([{"$match": {"status": "shipped"}}, {"$limit": 2}])

    list_html = body(await client.get("/c/orders/query", params={"q": mql}))
    assert 'class="seg"' in list_html
    assert 'class="doc-list"' in list_html
    assert 'class="kv-root"' in list_html
    assert 'name="view" value="list"' in list_html

    json_html = body(
        await client.get("/c/orders/query", params={"q": mql, "view": "json"})
    )
    assert 'class="doc-list"' in json_html
    assert 'class="j-root"' in json_html
    assert 'name="view" value="json"' in json_html

    table_html = body(
        await client.get("/c/orders/query", params={"q": mql, "view": "table"})
    )
    assert 'class="schema-card query-answer"' in table_html
    assert 'class="schema-head' in table_html
    assert 'name="view" value="table"' in table_html
