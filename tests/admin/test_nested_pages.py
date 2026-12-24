"""Feature tests for nested document views (list, JSON, table), drill-down pages, XSS escaping, and accessibility."""

from __future__ import annotations

import re
from collections.abc import Callable
from html import unescape
from typing import Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.a11y import scan_a11y
from tests.support.admin import AdminClient
from tests.support.admin_flow import shown_text
from tests.support.database import init_on

pytestmark = pytest.mark.feature

COMPANIES: list[dict[str, Any]] = [
    {
        "name": "Hill Tea Co",
        "founded": 1996,
        "hq": {
            "city": "Paris",
            "country": "FR",
            "geo": {"lat": 48.86, "lng": 2.35},
        },
        "departments": [
            {
                "name": "Sales",
                "budget": 120000,
                "employees": [
                    {
                        "name": "Ann",
                        "role": "lead",
                        "skills": ["python", "sql"],
                    },
                    {"name": "Bob", "role": "analyst", "skills": []},
                ],
            },
            {"name": "Ops", "budget": 80000, "employees": []},
        ],
        "tags": ["supplier", "preferred"],
        "meta": {"tier": "gold", "contract": {"terms": {"net_days": 30}}},
        "remark": "<script>alert(1)</script>",
    },
    {
        "name": "Sweet Mill",
        "founded": 2010,
        "hq": {
            "city": "Berlin",
            "country": "DE",
            "geo": {"lat": 52.5, "lng": 13.4},
        },
        "departments": [{"name": "Quality", "budget": 50000, "employees": []}],
        "tags": [],
        "meta": {"tier": "silver"},
        "remark": "n/a",
    },
]


class Geo(BaseModel):
    lat: float
    lng: float


class Hq(BaseModel):
    city: str
    country: str
    geo: Geo


class Employee(BaseModel):
    name: str
    role: str
    skills: list[str] = Field(default_factory=list)


class Department(BaseModel):
    name: str
    budget: int
    employees: list[Employee] = Field(default_factory=list)


class Terms(BaseModel):
    net_days: int


class Contract(BaseModel):
    terms: Terms


class Meta(BaseModel):
    tier: str
    contract: Contract | None = None


class Company(Document):
    name: str
    founded: int
    hq: Hq
    departments: list[Department] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    meta: Meta
    remark: str = ""

    class Settings:
        name = "companies"


MODELS: tuple[type[Document], ...] = (Company,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, list[str]]:
    result = await scratch_db["companies"].insert_many(
        [dict(item) for item in COMPANIES]
    )
    client = await make_client()
    return client, [str(i) for i in result.inserted_ids]


def _heads_of(html: str) -> list[str]:
    return [
        re.sub(r"<[^>]+>", "", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)
    ]


# ------------------------------------------------------------------ the views


async def test_the_list_view_is_the_default_and_the_three_views_are_one_switch(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies")).text
    assert page.count('class="doc-card"') == 2
    for name in ("List view", "JSON view", "Table view"):
        assert f'title="{name}"' in page
    assert (
        r'class="seg-item active" href="/c/companies" aria-current="page" title="List view">List<'
        in page
    )
    assert 'href="/c/companies?view=json"' in page
    assert 'href="/c/companies?view=table"' in page


async def test_the_list_view_shows_documents_as_key_value_lines(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    page = (await client.get("/c/companies")).text
    assert '<span class="k">name</span>' in page
    assert "Hill Tea Co" in page
    assert "Sweet Mill" in page
    assert f'href="/c/companies/d/{ids[0]}"' in page
    assert "<table" not in page.split('id="doc-list"')[1]


async def test_nested_values_open_in_place_with_their_size_in_the_summary(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies")).text
    assert '<details class="kv-nest"' in page
    assert "[] 2 items" in page
    assert "{} 4 fields" in page or "{} 3 fields" in page
    for text in ("Sales", "Ann", "python", "net_days", "48.86"):
        assert text in page
    assert '<span class="k">0</span>' in page


async def test_there_are_buttons_to_expand_and_collapse_everything(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies")).text
    assert 'data-toggle-all="open"' in page
    assert 'data-toggle-all="close"' in page
    assert 'id="doc-list"' in page


async def test_the_json_view_writes_extended_json_that_folds(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    page = unescape((await client.get("/c/companies?view=json")).text)
    assert f'ObjectId("{ids[0]}")' in page
    assert '"Hill Tea Co"' in page
    assert '<details class="j-nest"' in page
    assert '<span class="meta">2 items</span>' in page
    assert page.count('class="j-root"') == 2


async def test_the_json_view_gets_commas_and_closing_brackets_right(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies?view=json")).text
    root = page.split('class="j-root"')[1].split("</article>")[0]
    assert root.count('<details class="j-nest"') == root.count(
        "j-line j-close"
    )
    plain = unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", root)))
    assert '"name": "Hill Tea Co",' in plain
    assert '"remark": "<script>alert(1)</script>" }' in plain


async def test_the_table_view_is_flat_and_opens_one_level_of_nested_objects(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies?view=table")).text
    heads = _heads_of(page)
    for name in ("hq.city", "hq.country", "departments", "founded", "name"):
        assert name in heads
    assert "hq" not in heads
    assert "Paris" in page
    assert page.count("<table") == 1
    assert 'class="doc-card"' not in page


async def test_a_nested_cell_of_the_table_is_a_way_in_not_an_open_table(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    page = shown_text((await client.get("/c/companies?view=table")).text)
    assert f'href="/c/companies/d/{ids[0]}/in?path=departments"' in page
    assert re.search(r'class="chip-in mono"[^>]*>\[[23]\]', page)
    assert "Ann" not in page


async def test_the_view_is_kept_in_the_links_of_the_page(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = unescape(
        (
            await client.get(
                "/c/companies?view=table&f=founded%7Cabove%7C1000&sort=name"
            )
        ).text
    )
    assert 'name="view" value="table"' in page
    assert "view=json" in page
    assert "view=table" in page


async def test_an_unknown_view_is_the_list(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies?view=gallery")).text
    assert 'class="doc-card"' in page


async def test_the_list_and_json_views_can_be_sorted(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    for view in ("list", "json"):
        down = (
            await client.get(f"/c/companies?view={view}&sort=-founded")
        ).text
        assert down.index("Sweet Mill") < down.index("Hill Tea Co")
        up = (await client.get(f"/c/companies?view={view}&sort=founded")).text
        assert up.index("Hill Tea Co") < up.index("Sweet Mill")
        assert "chip-sort" in up


async def test_columns_are_chosen_in_the_table_view_only(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    assert "Show these columns" not in (await client.get("/c/companies")).text
    table = (await client.get("/c/companies?view=table")).text
    assert "Show these columns" in table
    for path in ("hq.geo.lat", "departments.employees.name", "meta.tier"):
        assert f'value="{path}"' in table
    assert re.search(r'value="hq.city"[^>]*checked', table)
    chosen = (
        await client.get("/c/companies?view=table&cols=name&cols=hq.geo.lat")
    ).text
    assert "hq.geo.lat" in _heads_of(chosen)
    assert "founded" not in _heads_of(chosen)
    assert "48.86" in chosen


async def test_an_unknown_column_is_said_and_the_default_is_used(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies?view=table&cols=nonsense")).text
    assert "nonsense" in page
    assert "no such field" in page.lower()
    assert "hq.city" in _heads_of(page)


async def test_a_path_through_an_array_is_a_cell_with_the_values(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (
        await client.get(
            "/c/companies?view=table&cols=name&cols=departments.name"
        )
    ).text
    assert "departments.name" in _heads_of(page)
    assert "[2]" in page


# ---------------------------------------------------------------- going inside


async def test_inside_shows_an_array_of_objects_as_a_table_with_a_trail(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    response = await client.get(f"/c/companies/d/{ids[0]}/in?path=departments")
    assert response.status_code == 200
    page = response.text
    assert _heads_of(page)[:4] == ["#", "name", "budget", "employees"]
    assert "Sales" in page
    assert "120000" in page
    assert 'aria-label="Where you are in the document"' in page
    assert f'href="/c/companies/d/{ids[0]}"' in page
    assert r'aria-current="page">departments<' in page
    expected = f"/c/companies/d/{ids[0]}/in?path=departments.0.employees"
    assert expected in page.replace("&amp;", "&")


async def test_inside_goes_as_deep_as_the_data_does(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    base = f"/c/companies/d/{ids[0]}/in"
    employees = (await client.get(f"{base}?path=departments.0.employees")).text
    assert "Ann" in employees
    assert "analyst" in employees
    assert f"{base}?path=departments.0.employees.0.skills" in employees
    skills = (
        await client.get(f"{base}?path=departments.0.employees.0.skills")
    ).text
    assert "python" in skills
    assert "sql" in skills
    assert f'href="{base}?path=departments.0"' in skills


async def test_inside_shows_an_object_as_field_and_value(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    page = (await client.get(f"/c/companies/d/{ids[0]}/in?path=meta")).text
    assert _heads_of(page)[:2] == ["Field", "Value"]
    assert "tier" in page
    assert "gold" in page
    assert "/in?path=meta.contract" in page


async def test_a_path_that_leads_nowhere_is_a_clear_page(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    for path in ("nope", "departments.9", "name.x"):
        response = await client.get(f"/c/companies/d/{ids[0]}/in?path={path}")
        assert response.status_code == 404
        assert "nothing at this path" in response.text
    missing = await client.get(f"/c/companies/d/{ObjectId()}/in?path=meta")
    assert missing.status_code == 404


async def test_inside_needs_the_key_like_every_page(
    make_client: Callable[..., Any],
) -> None:
    client = await make_client(signed_in=False)
    assert (await client.get("/c/companies/d/x/in?path=a")).status_code == 401


# --------------------------------------------------------------------- markup


async def test_nothing_in_a_value_becomes_markup_in_any_view(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    for url in (
        "/c/companies",
        "/c/companies?view=json",
        "/c/companies?view=table&cols=name&cols=remark",
    ):
        page = (await client.get(url)).text
        assert "<script>alert(1)</script>" not in page
    json_page = (await client.get("/c/companies?view=json")).text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in json_page.replace(
        "&#34;", '"'
    )


# -------------------------------------------------- embedded role enforcement


async def test_every_view_and_the_way_in_show_every_row_the_role_reaches(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Company)
    inserted = await scratch_db["companies"].insert_many(
        [dict(item) for item in COMPANIES]
    )
    old, young = [str(i) for i in inserted.inserted_ids]
    client = await make_embedded_client(models=[Company])
    for view in ("list", "json", "table"):
        page = (await client.get(f"/c/companies?view={view}")).text
        assert "Hill Tea Co" in page
        assert "Sweet Mill" in page
    assert (
        await client.get(f"/c/companies/d/{old}/in?path=meta")
    ).status_code == 200
    assert (
        await client.get(f"/c/companies/d/{young}/in?path=meta")
    ).status_code == 200


# ---------------------------------------------------------------- accessibility


async def test_all_three_views_and_the_way_in_pass_the_scan(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, ids = world
    for url in (
        "/c/companies",
        "/c/companies?view=json",
        "/c/companies?view=table",
        f"/c/companies/d/{ids[0]}/in?path=departments",
        f"/c/companies/d/{ids[0]}/in?path=meta",
    ):
        assert scan_a11y((await client.get(url)).text) == [], url


async def test_nested_fields_can_be_sorted_by_and_are_suggested(
    world: tuple[AdminClient, list[str]],
) -> None:
    client, _ = world
    page = (await client.get("/c/companies?view=list&sort=hq.geo.lat")).text
    assert "<span>hq.geo.lat</span>" in page
    options = page.split('id="sort-fields"')[1].split("</datalist>")[0]
    assert '<option value="hq.geo.lat">' in options
