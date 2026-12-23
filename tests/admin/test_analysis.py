"""Feature tests for the admin analysis page: step parsing, Frame/pipeline building, charts, and saving."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import AnalysisError
from beanie.fields import PydanticObjectId
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._analysis import (
    MAX_STEPS,
    Step,
    build,
    parse_aggregations,
    parse_step,
    parse_steps,
)
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    failpoint_database,
    open_admin_client,
)
from tests.support.database import init_on, server_dsn
from tests.support.failpoint import failpoint
from tests.support.notebook_runner import use_local_notebooks

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}

GROUPED = (
    "?s="
    + quote("filter|status|is|paid")
    + "&s="
    + quote("group|status|n=count,revenue=sum:total")
)

SAVE_DATA = {
    "name": "paid_by_status",
    "s": ["filter|status|is|paid", "group|status|n=count,revenue=sum:total"],
}


class Customer(Document):
    name: str
    country: str

    class Settings:
        name = "customers"


class Order(Document):
    status: str
    total: float
    customer_id: PydanticObjectId | None = None

    class Settings:
        name = "orders"


class LeftoverRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "leftover"


class LocationRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "location"


class LooseRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "loose"


MODELS: tuple[type[Document], ...] = (
    Customer,
    Order,
    LeftoverRow,
    LocationRow,
    LooseRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[Callable[..., Any], ModelCatalog]:
    await init_on(scratch_db, Customer, Order)
    ann = (
        await scratch_db["customers"].insert_one(
            {"name": "Ann", "country": "NO"}
        )
    ).inserted_id
    bob = (
        await scratch_db["customers"].insert_one(
            {"name": "Bob", "country": "IT"}
        )
    ).inserted_id
    await scratch_db["orders"].insert_many(
        [
            {"status": "paid", "total": 10.0, "customer_id": ann},
            {"status": "paid", "total": 30.0, "customer_id": ann},
            {"status": "paid", "total": 5.0, "customer_id": bob},
            {"status": "open", "total": 7.0, "customer_id": bob},
            {"status": "open", "total": 1.0, "customer_id": None},
        ]
    )
    catalog = ModelCatalog.build([Customer, Order])

    async def start(**options: Any) -> AdminClient:
        return await make_client(
            AdminConfig(key=KEY, **options), models=[Customer, Order]
        )

    return start, catalog


def steps(*texts: str) -> list[Step]:
    return parse_steps(list(texts))


def roots(catalog: ModelCatalog) -> dict[str, Any]:
    return {name: view.schema.root for name, view in catalog.views.items()}


def rows_text(html: str) -> list[str]:
    return re.findall(r'<td class="cell[^"]*"[^>]*>([^<]*)</td>', html)


# --------------------------------------------------------------------- reading


@pytest.mark.parametrize(
    "text, expected",
    [
        ("teleport|x", "unknown step 'teleport'"),
        ("filter|status|nope|x", "unknown operator"),
        ("filter|status|is", "needs a value"),
        ("limit|abc", "whole number"),
        ("limit|0", "between 1 and 1000"),
        ("limit|100000", "between 1 and 1000"),
        ("sort|status|sideways", "asc or desc"),
        ("sort|", "asc or desc"),
        ("join|customers", "collection and a field"),
        ("join|customers|customer_id|_id|outer", "join is one of"),
        ("group|", "fields to group by"),
        ("group|,|n=count", "fields to group by"),
        ("group|status", "fields to group by"),
        ("group|status|n=whatever", "unknown function 'whatever'"),
        ("group|status|n=count:total", "count takes no field"),
        ("group|status|total=sum", "sum needs a field"),
        ("group|status|bad name=count", "not a usable result name"),
        ("group|status|_id=count", "not a usable result name"),
        ("group|status|n=count,n=count", "same name"),
    ],
)
def test_a_bad_step_is_an_error_in_plain_words(
    text: str, expected: str
) -> None:
    with pytest.raises(AnalysisError) as caught:
        parse_step(text)
    assert expected in str(caught.value)
    assert caught.value.beanie_hint


def test_the_largest_rows_value_is_a_setting() -> None:
    assert parse_step("limit|1000").text() == "limit|1000"
    with pytest.raises(AnalysisError, match="between 1 and 1000") as caught:
        parse_step("limit|1001")
    assert caught.value.beanie_hint
    assert parse_step("limit|5000", max_rows=5000).text() == "limit|5000"
    with pytest.raises(AnalysisError, match="between 1 and 50") as caught:
        parse_steps(["limit|51"], max_rows=50)
    assert caught.value.beanie_hint


def test_a_step_is_read_into_its_parts_and_back() -> None:
    assert parse_step("filter|status|is|paid").args == ("status", "is", "paid")
    assert parse_step("limit|5").text() == "limit|5"
    group = parse_step("group|status,country|n=count, revenue=sum:total")
    assert group.args == ("status,country", "n=count,revenue=sum:total")
    assert parse_aggregations("a=avg:x") == [("a", "avg", "x")]


def test_a_value_may_contain_the_separator() -> None:
    assert parse_step("filter|note|is|a|b").args == ("note", "is", "a|b")


def test_too_many_steps_are_refused() -> None:
    with pytest.raises(AnalysisError, match="at most") as caught:
        parse_steps(["limit|1"] * (MAX_STEPS + 1))
    assert caught.value.beanie_hint


# -------------------------------------------------------------------- building


def test_steps_become_a_pipeline_in_order(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps(
            "filter|status|is|paid",
            "group|status|n=count,revenue=sum:total",
            "sort|revenue|desc",
            "limit|3",
        ),
        roots(catalog),
        catalog.views,
    )
    kinds = [next(iter(stage)) for stage in built.pipeline]
    assert kinds == ["$match", "$group", "$project", "$sort", "$limit"]
    assert built.pipeline[0] == {"$match": {"status": "paid"}}
    assert built.pipeline[3] == {"$sort": {"revenue": -1}}
    assert built.by == ("status",)
    assert built.measures == ("n", "revenue")


def test_a_join_makes_a_lookup_and_its_fields_can_be_used_after(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps(
            "join|customers|customer_id|_id|inner",
            "filter|customer.country|is|NO",
        ),
        roots(catalog),
        catalog.views,
    )
    kinds = [next(iter(stage)) for stage in built.pipeline]
    assert kinds == ["$lookup", "$unwind", "$match"]
    assert built.pipeline[0]["$lookup"]["from"] == "customers"


@pytest.mark.parametrize(
    "texts, message",
    [
        (["filter|nope|is|1"], "no field 'nope'"),
        (["sort|nope|asc"], "no field 'nope'"),
        (["group|nope|n=count"], "no field 'nope'"),
        (["group|status|t=sum:nope"], "no field 'nope'"),
        (["group|status|n=count", "sort|total|asc"], "no field 'total'"),
        (["group|status|n=count", "join|customers|status"], "before grouping"),
        (["join|payments|status"], "not a collection you can join"),
        (["join|customers|nope"], "no field 'nope'"),
        (["join|customers|customer_id|nope"], "not a field"),
        (
            ["join|customers|customer_id", "filter|customer.nope|is|1"],
            "no field",
        ),
    ],
)
def test_a_step_that_names_something_unknown_is_refused(
    world: tuple[Callable[..., Any], ModelCatalog],
    texts: list[str],
    message: str,
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    with pytest.raises(AnalysisError, match=message) as caught:
        build(view, steps(*texts), roots(catalog), catalog.views)
    assert caught.value.beanie_hint


def test_the_python_is_the_same_frame(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps(
            "filter|status|is|paid",
            "join|customers|customer_id|_id|left",
            "group|status|n=count,revenue=sum:total",
            "sort|revenue|desc",
            "limit|3",
        ),
        roots(catalog),
        catalog.views,
    )
    code = built.python
    assert "from beanie.queries import Frame" in code
    assert "beanie._odm" not in code
    assert "from beanie.agg import Count, Sum" in code
    assert "Frame(Order)" in code
    assert ".filter(Order.status == 'paid')" in code
    assert ".join(Customer, left_on=Order.customer_id" in code
    assert (
        ".group_by(Order.status).agg(n=Count(), revenue=Sum(Order.total))"
        in code
    )
    assert ".sort('-revenue')" in code
    assert ".limit(3)" in code
    assert "from tests.admin.test_analysis import Customer, Order" in code
    compile(
        code.replace("rows = await (", "rows = (", 1), "<analysis>", "exec"
    )


def test_comparisons_read_as_field_expressions_and_stay_the_same_filter(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps(
            "filter|status|is_not|open",
            "filter|total|above|5",
            "filter|total|below|50",
            "filter|status|contains|pa",
        ),
        roots(catalog),
        catalog.views,
    )
    code = built.python
    assert ".filter(Order.status != 'open')" in code
    assert ".filter(Order.total > 5.0)" in code
    assert ".filter(Order.total < 50.0)" in code
    assert "'$regex'" in code
    match = str(built.pipeline[0]["$match"])
    assert "'$ne': 'open'" in match
    assert "'$gt': 5.0" in match
    assert "'$lt': 50.0" in match


def test_no_steps_is_an_empty_pipeline(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(view, [], roots(catalog), catalog.views)
    assert built.pipeline == []


# -------------------------------------------------------------------- the page


async def test_with_no_steps_the_collection_is_shown_as_it_is(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    response = await client.get("/c/orders/analysis")
    assert response.status_code == 200
    assert "No steps yet" in response.text
    assert "paid" in response.text


async def test_bars_default_to_the_group_key_and_the_first_measure(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = "?s=" + quote("group|status|n=count,revenue=sum:total")
    html = (await client.get("/c/orders/analysis" + query)).text
    cells = rows_text(html)
    assert "paid" in cells
    assert "45.0" in cells
    assert 'data-beanie-chart="bar"' not in html
    bars = (await client.get("/c/orders/analysis" + query + "&show=bar")).text
    assert 'data-beanie-chart="bar"' in bars
    assert '<svg class="bc-svg"' in bars
    assert "n by status" in bars


async def test_a_join_and_a_filter_on_the_joined_collection(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = (
        "?s="
        + quote("join|customers|customer_id|_id|inner")
        + "&s="
        + quote("filter|customer.country|is|NO")
        + "&s="
        + quote("group|status|n=count")
    )
    html = (await client.get("/c/orders/analysis" + query)).text
    assert "paid" in rows_text(html)
    assert "2" in rows_text(html)


async def test_the_python_and_the_pipeline_are_shown_in_their_own_views(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = "?s=" + quote("group|status|n=count")
    python = (
        await client.get("/c/orders/analysis" + query + "&view=python")
    ).text
    python_code = _extract_generated_python(python)
    assert "Frame(Order)" in python_code
    assert "$group" not in python_code
    pipeline = (
        await client.get("/c/orders/analysis" + query + "&view=pipeline")
    ).text
    pipeline_code = _extract_generated_pipeline(pipeline)
    assert "$group" in pipeline_code
    assert "Frame(Order)" not in pipeline_code


async def test_adding_a_step_redirects_to_an_address_that_holds_it(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    first = await client.get(
        "/c/orders/analysis",
        params={"add": "filter", "a1": "status", "a2": "is", "a3": "paid"},
    )
    assert first.status_code == 303
    location = first.headers["location"]
    assert "s=filter%7Cstatus%7Cis%7Cpaid" in location
    second = await client.get(
        "/c/orders/analysis",
        params=[
            ("s", "filter|status|is|paid"),
            ("add", "limit"),
            ("a1", "2"),
        ],
    )
    assert second.status_code == 303
    assert second.headers["location"].count("s=") == 2


async def test_a_bad_step_is_a_message_not_a_crash(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    for query in (
        "?s=teleport%7Cx",
        "?s=filter%7Cnope%7Cis%7C1",
        "?add=limit&a1=abc",
        "?s=join%7Cpayments%7Cstatus",
    ):
        response = await client.get("/c/orders/analysis" + query)
        assert response.status_code == 200, query
        assert 'role="alert"' in response.text, query


async def test_what_is_typed_is_escaped(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = "?s=" + quote("filter|status|is|<script>alert(1)</script>")
    html = (await client.get("/c/orders/analysis" + query)).text
    assert "<script>alert(1)</script>" not in html


async def test_a_join_cannot_reach_a_collection_the_panel_hides(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = "?s=" + quote("join|_beanie_admin|status")
    html = (await client.get("/c/orders/analysis" + query)).text
    assert "not a collection you can join" in html


async def test_the_result_is_capped_and_says_so(
    world: tuple[Callable[..., Any], ModelCatalog],
    scratch_db: AsyncDatabase[Any],
) -> None:
    start, _ = world
    await scratch_db["orders"].insert_many(
        [{"status": "bulk", "total": 1.0} for _ in range(150)]
    )
    client = await start()
    html = (await client.get("/c/orders/analysis")).text
    assert "Only the first rows are shown" in html


async def test_analysis_works_in_read_only_mode(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start(mode=Mode.READ_ONLY)
    query = "?s=" + quote("group|status|n=count")
    response = await client.get("/c/orders/analysis" + query)
    assert response.status_code == 200
    cells = rows_text(response.text)
    assert "paid" in cells
    assert "open" in cells


# ------------------------------------------------------------------ the design


async def test_steps_are_numbered_cards_after_the_source(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    assert '<span class="step-n">1</span>' in html
    assert '<span class="step-title">Source</span>' in html
    assert '<span class="step-n">3</span>' in html
    assert '<span class="step-title">Group</span>' in html
    assert "by status: n=count,revenue=sum:total" in html
    assert "+ Add a step" in html


async def test_the_side_lists_the_fields_of_the_model_with_types(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis")).text
    assert "Fields of Order" in html
    assert '<span class="type type-dec">' not in html
    assert '<span class="type type-int">double</span>' in html
    assert '<span class="type type-string">string</span>' in html
    assert "not from a sample of data" in html


async def test_the_group_key_is_the_first_column(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    heads = re.findall(r'<th scope="col">([^<]*)</th>', html)
    assert heads[0] == "status"


async def test_bars_and_line_are_other_ways_to_look_at_the_result(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    bars = (
        await client.get(
            "/c/orders/analysis" + GROUPED + "&show=bar&x=status&y=n"
        )
    ).text
    assert 'class="an-table"' not in bars
    assert 'data-beanie-chart="bar"' in bars
    assert '<svg class="bc-svg"' in bars
    line = (
        await client.get(
            "/c/orders/analysis" + GROUPED + "&show=line&x=status&y=n"
        )
    ).text
    assert 'class="an-table"' not in line
    assert 'data-beanie-chart="line"' in line
    assert '<svg class="bc-svg"' in line


async def test_the_page_ends_with_how_the_result_was_made(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    assert "The same thing in Python" not in html
    assert 'class="pill pill-ok">exact' in html
    assert "every step is plain Frame" in html
    python_html = (
        await client.get("/c/orders/analysis" + GROUPED + "&view=python")
    ).text
    assert 'data-copy="#analysis-python"' in python_html


async def test_there_is_no_switch_for_the_view_any_more(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    assert "seg-switch" not in html
    assert ">Bars</a>" not in html


async def test_show_as_is_the_last_step_of_the_list(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    assert '<span class="step-title">Show as</span>' in html
    assert '<span class="step-detail">Table</span>' in html
    assert html.index("Show as") > html.index('<span class="step-title">Group')
    bars = (
        await client.get(
            "/c/orders/analysis" + GROUPED + "&show=bar&x=status&y=n"
        )
    ).text
    assert '<span class="step-detail">Bar: n by status</span>' in bars
    assert 'data-beanie-chart="bar"' in bars
    assert 'class="an-table"' not in bars


async def test_the_axes_come_from_the_columns_of_the_result(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (
        await client.get(
            "/c/orders/analysis" + GROUPED + "&show=bar&x=status&y=revenue"
        )
    ).text
    assert "revenue by status" in html
    wrong = (
        await client.get(
            "/c/orders/analysis" + GROUPED + "&show=bar&x=status&y=nothing"
        )
    ).text
    assert "has no column" in wrong


async def test_show_as_emits_real_chart_call_in_python_only(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (
        await client.get(
            "/c/orders/analysis"
            + GROUPED
            + "&show=bar&x=status&y=n&view=python"
        )
    ).text
    generated = _extract_generated_python(html)
    assert "from beanie import charts as chart" in generated
    assert 'chart.bar(rows, x="status", y="n")' in generated
    pipeline = (
        await client.get(
            "/c/orders/analysis"
            + GROUPED
            + "&show=bar&x=status&y=n&view=pipeline"
        )
    ).text
    assert "show" not in _extract_generated_pipeline(pipeline)


async def test_the_footer_says_how_many_documents_were_read(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis" + GROUPED)).text
    foot = html.split('class="an-foot"')[1]
    assert "5 documents read" in foot
    assert "reads the whole collection" in foot


async def test_a_page_without_steps_does_not_claim_a_read_count(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis")).text
    assert "documents read" not in html


async def test_an_analysis_can_be_saved_as_a_query_and_opened_there(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    saved = await client.post(
        "/c/orders/analysis/save", data=SAVE_DATA, headers=TOKEN
    )
    assert saved.status_code == 303, saved.text[-700:]
    assert "/c/orders/query" in saved.headers["location"]
    assert "use=paid_by_status" in saved.headers["location"]
    page = await client.get(saved.headers["location"])
    assert page.status_code == 200
    assert "$group" in page.text
    assert "paid_by_status" in page.text


async def test_saving_an_analysis_needs_the_token(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    saved = await client.post("/c/orders/analysis/save", data=SAVE_DATA)
    assert saved.status_code == 403


async def test_an_analysis_without_steps_is_not_saved(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    saved = await client.post(
        "/c/orders/analysis/save",
        data={"name": "nothing", "s": []},
        headers=TOKEN,
    )
    assert saved.status_code == 400
    assert "nothing to save" in saved.text


async def test_an_analysis_without_a_name_field_is_a_page_not_raw_json(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    saved = await client.post(
        "/c/orders/analysis/save",
        data={"s": ["filter|status|is|paid"]},
        headers=TOKEN,
    )
    assert saved.status_code == 400
    assert '{"detail"' not in saved.text
    assert "Give the analysis a name" in saved.text


async def test_a_bad_name_or_step_is_a_notice_not_a_crash(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    bad_step = await client.post(
        "/c/orders/analysis/save",
        data={"name": "x", "s": ["teleport|x"]},
        headers=TOKEN,
    )
    assert bad_step.status_code == 400
    assert "unknown step" in bad_step.text
    bad_name = await client.post(
        "/c/orders/analysis/save",
        data={**SAVE_DATA, "name": " "},
        headers=TOKEN,
    )
    assert bad_name.status_code == 400
    assert "Give the analysis a name" in bad_name.text


async def test_the_page_offers_to_save_only_when_there_are_steps(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    with_steps = (await client.get("/c/orders/analysis" + GROUPED)).text
    assert "/c/orders/analysis/save" in with_steps
    assert "Save analysis" in with_steps
    empty = (await client.get("/c/orders/analysis")).text
    assert "/c/orders/analysis/save" not in empty


# ------------------------------------------------------- consecutive sort calls


def test_two_sorts_in_a_row_are_one_sort_with_both_keys(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps("group|status|n=count", "sort|n|desc", "sort|status|asc"),
        roots(catalog),
        catalog.views,
    )
    stages = [next(iter(stage)) for stage in built.pipeline]
    assert stages == ["$group", "$project", "$sort"]
    assert list(built.pipeline[-1]["$sort"].items())[0] == ("n", -1)
    assert ".sort('-n')" in built.python


def test_a_step_between_two_sorts_makes_two_sorts(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps(
            "group|status|n=count", "sort|n|desc", "limit|2", "sort|status|asc"
        ),
        roots(catalog),
        catalog.views,
    )
    stages = [next(iter(stage)) for stage in built.pipeline]
    assert stages == ["$group", "$project", "$sort", "$limit", "$sort"]


def test_the_same_field_sorted_twice_in_a_row_is_an_analysis_error(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    with pytest.raises(
        AnalysisError, match="already has the field 'n'"
    ) as caught:
        build(
            view,
            steps("group|status|n=count", "sort|n|desc", "sort|n|asc"),
            roots(catalog),
            catalog.views,
        )
    assert caught.value.beanie_hint


async def test_the_page_shows_the_message_for_the_same_field_sorted_twice(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = (
        "?s="
        + quote("group|status|n=count")
        + "&s="
        + quote("sort|n|desc")
        + "&s="
        + quote("sort|n|asc")
    )
    response = await client.get("/c/orders/analysis" + query)
    assert response.status_code == 200
    assert "already has the field" in response.text


# ----------------------------------------------------------- step descriptions


def test_every_kind_of_step_has_a_line_and_a_card() -> None:
    texts = [
        "filter|status|is|paid",
        "filter|status|exists",
        "join|customers|customer_id|_id|left",
        "join|customers|customer_id|_id|inner",
        "group|status|n=count",
        "sort|n|desc",
        "sort|n|asc",
        "limit|5",
    ]
    found = steps(*texts)
    labels = [s.label() for s in found]
    assert labels == [
        "filter status = paid",
        "filter status exists",
        "join customers on customer_id = _id (left)",
        "join customers on customer_id = _id (inner)",
        "group by status: n=count",
        "sort by n down",
        "sort by n up",
        "limit 5",
    ]
    cards = [s.card() for s in found]
    assert cards[0] == ("Filter", "status = paid")
    assert cards[1] == ("Filter", "status exists")
    assert cards[2] == (
        "Join",
        "customers on customer_id = _id, keep all rows",
    )
    assert cards[3] == ("Join", "customers on customer_id = _id, keep matches")
    assert cards[4] == ("Group", "by status: n=count")
    assert cards[5] == ("Sort", "-n")
    assert cards[6] == ("Sort", "n")
    assert cards[7] == ("Limit", "5 rows")


def test_a_group_needs_a_result() -> None:
    with pytest.raises(AnalysisError, match="at least one result") as caught:
        steps("group|status|")
    assert caught.value.beanie_hint


def test_the_code_of_a_step_imports_what_its_values_need(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    some_id = "64b64b64b64b64b64b64b64b"
    built = build(
        view,
        steps(f"filter|customer_id|is|{some_id}"),
        roots(catalog),
        catalog.views,
    )
    assert "from bson import ObjectId" in built.python
    assert f"ObjectId('{some_id}')" in built.python


def test_a_comparison_is_written_as_python_and_a_set_of_tests_as_a_dict(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    _, catalog = world
    view = catalog.view("orders")
    assert view is not None
    built = build(
        view,
        steps("filter|total|above|5", "filter|status|is_not|open"),
        roots(catalog),
        catalog.views,
    )
    assert "Order.total > 5.0" in built.python
    assert "Order.status != 'open'" in built.python


async def test_a_chart_without_a_group_step_says_what_it_needs(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    html = (await client.get("/c/orders/analysis?show=bar")).text
    assert "A chart needs a group step with a number to measure." in html


async def test_a_column_that_is_not_in_the_result_cannot_be_drawn(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = "?s=" + quote("group|status|n=count") + "&show=bar&x=nope&y=n"
    html = (await client.get("/c/orders/analysis" + query)).text
    assert "The result has no column" in html
    assert "nope" in html


async def test_bars_of_empty_result_draw_nothing_and_say_so(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    query = (
        "?s="
        + quote("filter|total|below|0")
        + "&s="
        + quote("group|status|n=count")
        + "&show=bar"
    )
    html = (await client.get("/c/orders/analysis" + query)).text
    assert '<svg class="bc-svg"' not in html
    assert "The result has no column" in html or "A chart needs" in html


async def test_the_cost_of_the_pipeline_is_left_out_when_the_server_cannot_say() -> (
    None
):
    async with failpoint_database("analysis_explain") as db:
        await init_on(db, Customer, Order)
        await db["orders"].insert_one({"status": "paid", "total": 10.0})
        async with open_admin_client(db, models=[Customer, Order]) as client:
            async with failpoint(
                db.client,
                data={"failCommands": ["explain"], "errorCode": 2},
            ):
                query = "?s=" + quote("group|status|n=count")
                reply = await client.get("/c/orders/analysis" + query)
            assert reply.status_code == 200
            assert "paid" in rows_text(reply.text)
            assert "documents read" not in reply.text


async def test_rows_that_cannot_be_read_are_a_message_on_the_page() -> None:
    async with failpoint_database("analysis_agg") as db:
        await init_on(db, Customer, Order)
        await db["orders"].insert_one({"status": "paid", "total": 10.0})
        async with open_admin_client(db, models=[Customer, Order]) as client:
            async with failpoint(
                db.client,
                data={"failCommands": ["aggregate"], "errorCode": 2},
            ):
                query = "?s=" + quote("group|status|n=count")
                reply = await client.get("/c/orders/analysis" + query)
            assert reply.status_code == 200
            assert "Traceback" not in reply.text
            assert 'role="alert"' in reply.text


async def test_saving_in_a_collection_that_does_not_exist_is_a_404(
    world: tuple[Callable[..., Any], ModelCatalog],
) -> None:
    start, _ = world
    client = await start()
    reply = await client.post(
        "/c/nothing/analysis/save",
        data={"name": "x", "s": "group|status|n=count"},
        headers=TOKEN,
    )
    assert reply.status_code == 404
    assert "There is no such collection" in reply.text


def _extract_generated_python(html: str) -> str:
    card = re.search(
        r'<pre[^>]*id="analysis-python"[^>]*>(.*?)</pre>',
        html,
        re.DOTALL,
    )
    if card is not None:
        return unescape(re.sub(r"<[^>]+>", "", card.group(1)))
    tab = re.search(
        r'<pre class="code mono"[^>]*>(.*?)</pre>',
        html,
        re.DOTALL,
    )
    assert tab is not None, "no generated Python block found in HTML"
    return unescape(re.sub(r"<[^>]+>", "", tab.group(1)))


def _extract_generated_pipeline(html: str) -> str:
    card = re.search(
        r'<pre[^>]*id="analysis-pipeline"[^>]*>(.*?)</pre>',
        html,
        re.DOTALL,
    )
    if card is not None:
        return unescape(re.sub(r"<[^>]+>", "", card.group(1)))
    tab = re.search(
        r'<pre class="code mono"[^>]*>(.*?)</pre>',
        html,
        re.DOTALL,
    )
    assert tab is not None, "no generated pipeline block found in HTML"
    return unescape(re.sub(r"<[^>]+>", "", tab.group(1)))


def _extract_notebook_code(html: str) -> str:
    found = re.search(
        r'<input type="hidden" name="code" value="([^"]*)"',
        html,
        re.DOTALL,
    )
    assert found is not None, "no hidden notebook code input found in HTML"
    return unescape(found.group(1))


def _assert_only_frame_statements(code: str) -> None:
    tree = ast.parse(code.replace("rows = await (", "rows = (", 1))
    assigns = 0
    for node in tree.body:
        if isinstance(node, ast.Assign):
            assigns += 1
            assert len(node.targets) == 1
            assert isinstance(node.targets[0], ast.Name)
            assert node.targets[0].id == "rows"
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            assert isinstance(call.func, ast.Attribute)
            assert isinstance(call.func.value, ast.Name)
            assert call.func.value.id == "chart"
            assert len(call.args) == 1
            assert isinstance(call.args[0], ast.Name)
            assert call.args[0].id == "rows"
            for kw in call.keywords:
                assert isinstance(kw.value, ast.Constant)
                assert isinstance(kw.value.value, str)
        else:
            assert isinstance(node, (ast.Import, ast.ImportFrom)), (
                f"unexpected statement in generated Python: {ast.dump(node)}"
            )
            if isinstance(node, ast.Import):
                assert all(alias.name != "os" for alias in node.names)
    assert assigns == 1


@pytest.mark.parametrize(
    "show, extra_params",
    [
        (
            "bar",
            {"x": "status\nimport os\nos.system('pwned') #", "y": "n"},
        ),
        (
            "line",
            {"x": "status", "y": "n\r\n__import__('os').system('pwned')"},
        ),
        (
            "bar",
            {"x": "status'\n__import__('os').system('pwned')\n#", "y": "n"},
        ),
        (
            "bar",
            {"x": "status\r__import__('os').system('pwned') #", "y": "n"},
        ),
    ],
)
@pytest.mark.parametrize("view", ["result", "python"])
async def test_malicious_chart_axes_cannot_inject_python_into_generated_code(
    world: tuple[Callable[..., Any], ModelCatalog],
    tmp_path: Path,
    show: str,
    extra_params: dict[str, str],
    view: str,
) -> None:
    start, _ = world
    client = await start(
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path),
    )
    use_local_notebooks(client.app)
    params: list[tuple[str, str]] = [
        ("s", "filter|status|is|paid"),
        ("s", "group|status|n=count,revenue=sum:total"),
        ("show", show),
        ("view", view),
        *extra_params.items(),
    ]
    response = await client.get("/c/orders/analysis", params=params)
    assert response.status_code == 200
    if view == "python":
        generated = _extract_generated_python(response.text)
        _assert_only_frame_statements(generated)
        assert "import os" not in generated.splitlines()
        assert "__import__" not in generated
    else:
        assert 'id="analysis-python"' not in response.text
    notebook_code = _extract_notebook_code(response.text)
    _assert_only_frame_statements(notebook_code)
    assert "__import__" not in notebook_code


@pytest.mark.parametrize(
    "injected_col",
    [
        "label\nimport os\nos.system('pwned')",
        "label\r__import__('os').system('pwned') #",
    ],
)
@pytest.mark.parametrize("view", ["result", "python"])
async def test_extra_allow_column_name_with_newline_cannot_inject_python_into_chart_comment(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
    injected_col: str,
    view: str,
) -> None:
    await init_on(scratch_db, LooseRow)
    await scratch_db["loose"].insert_one({injected_col: "a", "amount": 5.0})
    client = await make_client(
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.LOCAL,
            notebook_uri=server_dsn(),
            notebook_folder=str(tmp_path),
        ),
        models=[LooseRow],
    )
    use_local_notebooks(client.app)
    response = await client.get(
        "/c/loose/analysis",
        params={
            "show": "bar",
            "x": injected_col,
            "y": "amount",
            "view": view,
        },
    )
    assert response.status_code == 200
    if view == "python":
        generated = _extract_generated_python(response.text)
        assert "chart.bar(rows," in generated
        _assert_only_frame_statements(generated)
        assert "import os" not in generated.splitlines()
    else:
        assert 'id="analysis-python"' not in response.text
    notebook_code = _extract_notebook_code(response.text)
    assert "chart.bar(rows," in notebook_code
    _assert_only_frame_statements(notebook_code)
