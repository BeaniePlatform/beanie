"""Feature tests for collection schema, indexes, field statistics, histogram edges, and database fault handling."""

from __future__ import annotations

import datetime as dt
import itertools
import math
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from bson import Decimal128
from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._field_stats import BUCKETS, bucket_edges, spread_of
from beanie.platform.admin._schema_pages import SchemaPages, index_notes
from tests.support.admin import (
    failpoint_database,
    open_admin_client,
)
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature

TTL_SECONDS = 100000
FIRST = dt.datetime.now(dt.UTC).replace(microsecond=0) + dt.timedelta(days=1)


class Measurement(Document):
    reading: int

    class Settings:
        name = "se_flat"


class FsDecRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "fs_dec"


class FsNumsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "fs_nums"


class FsTextRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "fs_text"


class MixColRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "mix_col"


class NotesRow(Document):
    text: str

    class Settings:
        name = "notes"


class OnlyMissingRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "only_missing"


class OrderedColRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "ordered_col"


class Address(BaseModel):
    city: str
    zip: int


class OrdersRow(Document):
    n: int
    status: str
    total: float | str
    created_at: dt.datetime
    address: Address
    password: str
    note: str | None = None

    class Settings:
        name = "orders"


class SeConstRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "se_const"


class SeNanRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "se_nan"


class SeOneRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "se_one"


class RaggedOrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class TieRow(Document):
    colour: str

    class Settings:
        name = "tie"


MODELS: tuple[type[Document], ...] = (
    Measurement,
    FsDecRow,
    FsNumsRow,
    FsTextRow,
    MixColRow,
    NotesRow,
    OnlyMissingRow,
    OrderedColRow,
    OrdersRow,
    SeConstRow,
    SeNanRow,
    SeOneRow,
    TieRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await scratch_db["orders"].insert_many(
        [
            {
                "n": i,
                "status": "paid" if i % 3 else "shipped",
                "total": "12.50" if i in (3, 4) else float(i * 10),
                "created_at": FIRST + dt.timedelta(days=i),
                "address": {"city": "Rome", "zip": 100 + i},
                "password": f"secret-{i}",
                "note": None if i % 2 else "x",
            }
            for i in range(30)
        ]
    )
    await scratch_db["orders"].create_index("status")
    await scratch_db["orders"].create_index("n")
    await scratch_db["orders"].create_index(
        "created_at", expireAfterSeconds=TTL_SECONDS
    )
    return scratch_db


def _models_by_collection(
    *models: type[Document],
) -> dict[str, type[Document]]:
    return {model.beanie_model.collection_name: model for model in models}


@pytest.fixture
async def read_service(scratch_db: AsyncDatabase[Any]) -> DataService:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models=_models_by_collection(*MODELS),
    )


def _body(response: httpx2.Response) -> str:
    assert response.status_code == 200, response.text[:400]
    return response.text


def _row_of(html: str, path: str) -> str:
    match = re.search(
        rf'<div class="schema-row[^"]*"[^>]*>\s*<span class="mono">{re.escape(path)}</span>(.*?)</div>',
        html,
        re.S,
    )
    assert match is not None, path
    return match.group(0)


def _ascending(edges: list[float]) -> bool:
    return all(a < b for a, b in itertools.pairwise(edges))


def test_no_document_of_the_shop_is_old_enough_for_the_ttl_index_to_remove() -> (
    None
):
    horizon = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=TTL_SECONDS)
    assert horizon + dt.timedelta(days=1) < FIRST


# ------------------------------------------------------------------- tabs


@pytest.mark.parametrize(
    "path, active",
    [
        ("/c/orders", "Documents"),
        ("/c/orders/schema", "Schema"),
        ("/c/orders/indexes", "Indexes"),
        ("/c/orders/query", "Query"),
    ],
)
async def test_every_page_of_a_collection_has_the_tabs(
    make_client: Callable[..., Any],
    shop: AsyncDatabase[Any],
    path: str,
    active: str,
) -> None:
    client = await make_client()
    html = _body(await client.get(path))
    for target in ("", "/schema", "/indexes", "/query"):
        assert f'href="/c/orders{target}"' in html
    assert 'href="/c/orders/stats"' not in html
    assert re.search(rf'class="tab active" href="[^"]*">{active}<', html)


@pytest.mark.parametrize(
    "path",
    [
        "/c/{}/schema",
        "/c/{}/indexes",
        "/c/{}/stats",
        "/c/{}/query",
    ],
)
async def test_the_pages_need_the_key_and_a_real_collection(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], path: str
) -> None:
    anonymous = await make_client(signed_in=False)
    assert (await anonymous.get(path.format("orders"))).status_code == 401
    client = await make_client()
    assert (await client.get(path.format("ghost"))).status_code == 404
    assert (await client.get(path.format("_beanie_admin"))).status_code == 404


# ------------------------------------------------------------------ schema


async def test_the_schema_lists_fields_types_and_how_often(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    for path in ("status", "created_at", "address", "address.city"):
        assert f">{path}<" in html
    assert "required" in html


async def test_nested_fields_are_indented(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    assert re.search(
        r'class="schema-row sd-1"[^>]*>\s*<span class="mono">address\.city<',
        html,
    )


async def test_a_field_with_two_real_types_is_warned_about(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    assert "total" in html
    assert "total has two types" in html
    assert "mixed types" in html
    link = re.search(r'href="([^"]*\$type[^"]*|[^"]*%24type[^"]*)"', html)
    assert link is not None, "a link to the documents of one type"
    target = link.group(1).replace("&amp;", "&")
    shown = _body(await client.get(target))
    assert "matching" in shown


async def test_the_documents_of_the_odd_type_can_be_found(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    raw = '{"total": {"$type": "string"}}'
    html = _body(await client.get("/c/orders", params={"raw": raw}))
    assert "2 matching" in html


async def test_the_model_of_the_collection_is_shown_as_code(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    assert "Document" in html
    assert 'data-copy="#model-code"' in html
    match = re.search(
        r'<pre class="model-code" id="model-code">(.*?)</pre>', html, re.S
    )
    assert match is not None
    code = match.group(1)
    assert "class " in code
    assert "status" in code


async def test_the_mixed_types_warning_names_the_shares_and_links(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    bar = html.split('class="callout callout-warn"')[1].split("</div>")[0]
    assert "total has two types" in bar
    assert "double in 93.3% of the documents" in bar
    assert "string in 6.7%" in bar
    assert ">Show those documents<" in bar


async def test_each_field_has_a_bar_of_its_types_and_the_shares_in_words(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    total = _row_of(html, "total")
    assert "double 93.3% · string 6.7%" in total
    assert total.count('class="seg ') == 2
    assert "seg-odd" in total
    status = _row_of(html, "status")
    assert "string" in status
    assert status.count('class="seg ') == 1
    note = _row_of(html, "note")
    assert "string 50.0% · null 50.0%" in note


async def test_present_and_notes_columns(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    assert r'class="mono present">100%<' in _row_of(html, "status")
    assert 'class="tag tag-mixed">mixed types<' in _row_of(html, "total")
    assert 'class="tag tag-required">required<' in _row_of(html, "status")


async def test_indexes_and_the_model_stand_at_the_side(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    side = html.split('class="schema-side"')[1]
    assert "_id_" in side
    assert "primary key" in side
    assert "status_1" in side
    assert "candidate to drop" in side
    assert ">Copy code<" in side
    assert 'data-copy="#model-code"' in side
    assert "generated from the schema above" in side


# ----------------------------------------------------------------- indexes


async def test_indexes_are_listed_with_their_keys_and_kind(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/indexes"))
    for name in ("_id_", "status_1", "n_1", "created_at_1"):
        assert name in html
    assert "status asc" in html
    assert "expires after 100000 s" in html


async def test_how_often_an_index_is_used_is_shown(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    await client.get("/c/orders?f=status|is|paid")
    html = _body(await client.get("/c/orders/indexes"))
    assert re.search(r"[\d,]+ times", html)


async def test_an_index_nobody_used_is_a_candidate_to_drop(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/indexes"))
    assert "never since" in html
    assert "a candidate to drop" in html
    match = re.search(r'<span class="mono">_id_</span>(.*?)</div>', html, re.S)
    assert match is not None
    assert "candidate to drop" not in match.group(1)
    assert "primary key" in match.group(1)


async def test_the_indexes_tab_is_a_card_like_the_other_screens(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/indexes"))
    assert 'class="schema-card"' in html
    head = re.search(r'<div class="schema-head index-grid">(.*?)</div>', html)
    assert head is not None
    assert re.findall(r"<span>(\w+)</span>", head.group(1)) == [
        "index",
        "keys",
        "kind",
        "used",
    ]
    assert 'class="tag">expires after 100000 s<' in html
    assert "<table" not in html


def test_every_index_gets_a_sentence_about_how_it_is_used() -> None:
    notes = index_notes(
        [
            {"name": "_id_", "ops": 99},
            {"name": "unknown", "ops": None},
            {"name": "idle", "ops": 0},
            {"name": "busy", "ops": 75},
            {"name": "some", "ops": 25},
        ]
    )
    by_name = {n["name"]: n for n in notes}
    assert by_name["_id_"]["note"] == "primary key"
    assert by_name["unknown"]["note"] == "how it is used is not known"
    assert "candidate to drop" in by_name["idle"]["note"]
    assert by_name["idle"]["tone"] == "warn"
    assert by_name["busy"]["note"] == "used by 75% of recent reads"
    assert by_name["busy"]["tone"] == "accent"
    assert by_name["some"]["note"] == "used by 25% of recent reads"
    assert by_name["some"]["tone"] == "muted"


# ------------------------------------------------------------- statistics


async def test_statistics_start_with_a_field_to_choose(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats"))
    assert 'name="field"' in html
    assert 'value="status"' in html
    assert 'value="password"' in html


async def test_statistics_of_a_text_field(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats?field=status"))
    assert "30 of 30 documents have it (100.0%)" in html
    assert "paid" in html
    assert "shipped" in html
    assert "66.7%" in html
    assert "33.3%" in html
    assert 'class="bar"' in html


async def test_statistics_of_a_number_show_the_spread(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats?field=n"))
    assert "smallest" in html
    assert "largest" in html
    assert "average" in html
    assert r'smallest<br><strong class="mono">0<' in html
    assert r'largest<br><strong class="mono">29<' in html
    assert "14.5" in html
    info = await shop.command("buildInfo")
    if tuple(info["versionArray"][:3]) >= (7, 0):
        assert "median" in html
        assert "need MongoDB 7.0" not in html
    else:
        assert "median<br>" not in html
        assert "need MongoDB 7.0" in html
    assert html.count('class="stat-row"') >= 10
    assert "data-beanie-chart" in html
    assert 'id="field-stats-histogram"' in html
    assert "<svg" in html


async def test_statistics_say_how_many_are_missing_or_null(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats?field=note"))
    assert "15 of them null" in html
    html = _body(await client.get("/c/orders/stats?field=address.city"))
    assert "30 of 30" in html


async def test_values_with_the_same_count_are_listed_by_value(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tie"].insert_many(
        [{"colour": colour} for colour in "dbcadbca" * 3]
    )
    client = await make_client()
    html = _body(await client.get("/c/tie/stats?field=colour"))
    section = html[html.index("Most common") :]
    found = re.findall(r"mono[^>]*>([abcd])<", section)
    assert found[:4] == ["a", "b", "c", "d"]


async def test_a_field_of_mixed_types_shows_the_mix(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats?field=total"))
    assert "double" in html
    assert "string" in html
    assert "6.7%" in html


@pytest.mark.parametrize(
    "field", ["ghost", "$where", "a b", "n; drop", "status.x"]
)
async def test_other_fields_are_a_notice_not_an_error(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], field: str
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/stats", params={"field": field}))
    assert "that can be looked at" in html


async def test_values_in_statistics_are_escaped(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["notes"].insert_many(
        [{"text": "<script>alert(1)</script>"} for _ in range(3)]
    )
    client = await make_client()
    html = _body(await client.get("/c/notes/stats?field=text"))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


@pytest.mark.parametrize(
    "tab", ["", "/schema", "/indexes", "/stats", "/query"]
)
async def test_every_tab_says_how_many_documents_there_are(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], tab: str
) -> None:
    client = await make_client()
    html = _body(await client.get(f"/c/orders{tab}"))
    assert "30 documents, estimated" in html


async def test_the_id_is_the_first_row_of_the_schema_and_the_order_is_the_documents(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    html = _body(await client.get("/c/orders/schema"))
    paths = re.findall(
        r'<div class="schema-row sd-0">\s*<span class="mono">([^<]+)</span>',
        html,
    )
    assert paths[0] == "_id"
    assert paths.index("n") < paths.index("status") < paths.index("total")


# -------------------------------------------- spread_of & bucket_edges edges


def test_a_normal_range_has_the_usual_number_of_buckets() -> None:
    edges = bucket_edges(1.0, 11.0)
    assert len(edges) == BUCKETS + 1
    assert _ascending(edges)
    assert edges[0] == pytest.approx(1.0)
    assert edges[-1] > 11.0


def test_a_constant_field_has_one_bucket_that_holds_the_value() -> None:
    edges = bucket_edges(5.0, 5.0)
    assert len(edges) == 2
    assert edges[0] <= 5.0 < edges[1]


@pytest.mark.parametrize(
    "low, high",
    [
        (math.nan, 1.0),
        (1.0, math.nan),
        (-math.inf, 1.0),
        (1.0, math.inf),
        (math.nan, math.nan),
    ],
)
def test_a_boundary_that_is_not_a_finite_number_gives_no_buckets(
    low: float, high: float
) -> None:
    assert bucket_edges(low, high) == []


def test_the_largest_float_has_no_upper_boundary_so_no_buckets() -> None:
    assert bucket_edges(1e308, 1.7976931348623157e308) == []


def test_a_range_too_narrow_for_the_float_step_is_one_valid_bucket() -> None:
    low = 1e16
    high = math.nextafter(low, math.inf)
    edges = bucket_edges(low, high)
    assert _ascending(edges)
    assert edges[0] <= low
    assert edges[-1] > high


async def test_a_field_with_numbers_has_figures_and_a_histogram(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["fs_nums"].insert_many([{"n": n} for n in range(1, 11)])
    spread = await spread_of(read_service, "fs_nums", "$n", [])
    info = await scratch_db.command("buildInfo")
    if tuple(info["versionArray"][:3]) >= (7, 0):
        assert [name for name, _ in spread["percentiles"]] == [
            "median",
            "90th percentile",
            "99th percentile",
        ]
        assert spread["percentiles_missing"] is False
    else:
        assert spread["percentiles"] == []
        assert spread["percentiles_missing"] is True
    assert sum(bucket["count"] for bucket in spread["histogram"]) == 10
    assert spread["histogram"][0]["share"] > 0


async def test_a_field_without_numbers_has_no_histogram(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["fs_text"].insert_many([{"n": "a"}, {"n": "b"}])
    spread = await spread_of(read_service, "fs_text", "$n", [])
    assert spread["histogram"] == []


async def test_numbers_of_the_decimal_type_are_counted_too(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["fs_dec"].insert_many(
        [{"n": Decimal128(str(n))} for n in range(1, 6)]
    )
    spread = await spread_of(read_service, "fs_dec", "$n", [])
    assert sum(bucket["count"] for bucket in spread["histogram"]) == 5


async def test_a_constant_number_field_has_a_histogram(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["se_const"].insert_many([{"n": 5}, {"n": 5}, {"n": 5}])
    spread = await spread_of(read_service, "se_const", "$n", [])
    assert [b["count"] for b in spread["histogram"]] == [3]


async def test_a_single_number_has_a_histogram(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["se_one"].insert_one({"n": 2.5})
    spread = await spread_of(read_service, "se_one", "$n", [])
    assert sum(b["count"] for b in spread["histogram"]) == 1


async def test_not_a_number_and_infinity_give_the_figures_without_buckets(
    read_service: DataService, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["se_nan"].insert_many(
        [{"n": 1.0}, {"n": float("nan")}, {"n": float("inf")}]
    )
    spread = await spread_of(read_service, "se_nan", "$n", [])
    assert spread["histogram"] == []


async def test_the_stats_page_of_a_constant_field_shows_no_error(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Measurement)
    await scratch_db["se_flat"].insert_many([{"reading": 5}, {"reading": 5}])
    client = await make_client(models=[Measurement])
    page = await client.get("/c/se_flat/stats", params={"field": "reading"})
    assert page.status_code == 200
    assert "the database refused the request" not in page.text
    assert "5 to" in page.text


# ------------------------------------ type_shares, document order, and faults


async def test_type_shares_and_document_order_on_real_collections(
    scratch_db: AsyncDatabase[Any], read_service: DataService
) -> None:
    pages = SchemaPages(SimpleNamespace(), None)
    await scratch_db["mix_col"].insert_many(
        [
            {"x": 1},
            {"x": 2},
            {"x": 3},
            {"x": 4},
            {"x": 5},
            {"x": 6},
            {"x": "text"},
            {"x": None},
            {"other": 1},
        ]
    )
    shares = await pages.type_shares(read_service, "mix_col", "x")
    assert shares is not None
    assert [kind for kind, _ in shares] == ["int", "string", "null"]
    assert sum(share for _, share in shares) == pytest.approx(1.0)
    assert shares[0][1] == pytest.approx(6 / 8)

    await scratch_db["only_missing"].insert_many([{"other": 1}, {"other": 2}])
    assert await pages.type_shares(read_service, "only_missing", "x") is None
    assert await pages.type_shares(read_service, "empty_col", "x") is None

    await scratch_db["ordered_col"].insert_one({"a": 1, "b": {"x": 1}})
    rows = [
        SimpleNamespace(depth=0, path="b"),
        SimpleNamespace(depth=1, path="b.x"),
        SimpleNamespace(depth=0, path="a"),
    ]
    ordered = await pages.in_document_order(read_service, "ordered_col", rows)
    assert [r.path for r in ordered] == ["a", "b", "b.x"]
    assert (
        await pages.in_document_order(read_service, "empty_col", rows) == rows
    )


async def test_type_shares_and_document_order_handle_access_and_mongo_errors() -> (
    None
):
    pages = SchemaPages(SimpleNamespace(), None)
    rows = [
        SimpleNamespace(depth=0, path="b"),
        SimpleNamespace(depth=0, path="a"),
    ]
    async with failpoint_database() as db:
        await init_on(db, RaggedOrdersRow, skip_indexes=True)
        models = _models_by_collection(RaggedOrdersRow)
        await db["orders"].insert_one({"x": 1})
        denied = DataService(
            db,
            Policy(mode=Mode.READ_ONLY, collections_deny=("orders",)),
            audit=MemoryAudit(),
            models=models,
        )
        assert await pages.type_shares(denied, "orders", "x") is None
        assert await pages.in_document_order(denied, "orders", rows) == rows

        allowed = DataService(
            db,
            Policy(mode=Mode.READ_ONLY),
            audit=MemoryAudit(),
            models=models,
        )
        async with failpoint(
            db.client,
            data={"failCommands": ["aggregate", "find"], "errorCode": 2},
        ):
            assert await pages.type_shares(allowed, "orders", "x") is None
            assert (
                await pages.in_document_order(allowed, "orders", rows) == rows
            )


async def test_a_statistic_that_cannot_be_computed_is_a_message() -> None:
    async with failpoint_database() as db:
        await init_on(db, OrdersRow, skip_indexes=True)
        await db["orders"].insert_many([{"n": i} for i in range(5)])
        async with open_admin_client(db, models=[OrdersRow]) as client:
            await client.get("/c/orders/schema")
            # the first aggregate lists the search indexes of the schema
            async with failpoint(
                db.client,
                mode={"skip": 1},
                data={"failCommands": ["aggregate"], "errorCode": 2},
            ):
                reply = await client.get("/c/orders/stats?field=n")
                assert reply.status_code == 200
                assert "database refused" in reply.text
