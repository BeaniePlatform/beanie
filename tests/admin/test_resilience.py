"""Feature tests ensuring unusual inputs and non-finite data never produce raw 500 errors."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

import httpx2
import pytest
from bson import Decimal128
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._numbers import plain_number
from beanie.platform.admin._pages import _attachment
from tests.support.admin import KEY, AdminClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class DecimalValuesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "decimal_values"


class ExportRow(Document):
    n: int = 0

    class Settings:
        name = "\u0442\u0435\u0441\u0442_export"


class OddValuesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "odd_values"


MODELS: tuple[type[Document], ...] = (
    DecimalValuesRow,
    OddValuesRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["odd_values"].insert_many(
        [
            {"name": "a", "score": math.nan},
            {"name": "b", "score": math.inf},
            {"name": "c", "score": -math.inf},
            {"name": "d", "score": 1.5},
        ]
    )
    return await make_client(AdminConfig(key=KEY, mode=Mode.FULL))


def test_non_finite_numbers_have_plain_text_representation() -> None:
    assert plain_number(math.inf) == "Infinity"
    assert plain_number(-math.inf) == "-Infinity"
    assert plain_number(math.nan) == "NaN"


async def test_table_and_query_pages_render_nan_and_infinity(
    panel: AdminClient,
) -> None:
    assert (await panel.get("/c/odd_values")).status_code == 200
    assert (
        await panel.get("/c/odd_values/query", params={"q": "{}"})
    ).status_code == 400


async def test_deeply_nested_json_in_query_and_export_does_not_500(
    panel: AdminClient,
) -> None:
    deep = "[" * 6000 + "]" * 6000
    query_reply = await panel.get("/c/odd_values/query", params={"q": deep})
    assert query_reply.status_code in (200, 400)
    export_reply = await panel.get(
        "/c/odd_values/export", params={"raw": deep}
    )
    assert export_reply.status_code in (200, 400)


async def test_non_ascii_digits_history_and_bad_analysis_filter_never_500(
    panel: AdminClient,
) -> None:
    bad_page = await panel.get("/c/odd_values", params={"page": "٣"})
    assert bad_page.status_code == 422
    assert bad_page.json()["detail"][0]["type"] == "int_parsing"

    bad_doc = await panel.get("/c/odd_values/d/٣")
    assert bad_doc.status_code == 400
    assert "not a valid ObjectId" in bad_doc.text

    history = await panel.get("/c/odd_values/history")
    assert history.status_code == 404
    assert history.json() == {"detail": "Not Found"}

    bad_analysis = await panel.get(
        "/c/odd_values/analysis", params={"s": "filter"}
    )
    assert bad_analysis.status_code == 200
    assert 'role="alert"' in bad_analysis.text


async def test_unexpected_error_is_written_to_error_log(
    make_client: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.FULL))

    @client.app.get("/boom-log")
    def boom() -> None:
        raise RuntimeError("boom logged error")

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=client.app, raise_app_exceptions=False
        ),
        base_url="http://testserver",
        headers=client.headers,
    ) as quiet:
        with caplog.at_level(logging.ERROR):
            reply = await quiet.get("/boom-log")
    assert reply.status_code == 500
    assert any(
        "boom logged error" in record.getMessage()
        or (record.exc_info and "boom logged error" in str(record.exc_info[1]))
        for record in caplog.records
    )


async def test_export_of_non_ascii_collection_name_succeeds(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, ExportRow, skip_indexes=True)
    await scratch_db["\u0442\u0435\u0441\u0442_export"].insert_one({"n": 1})
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[ExportRow]
    )
    reply = await client.get("/c/\u0442\u0435\u0441\u0442_export/export")
    assert reply.status_code == 200
    assert "attachment" in reply.headers["content-disposition"]


@pytest.mark.parametrize(
    "name",
    ['a"b.json', "a\r\nX: y.csv", "a\\b.csv", "тест.csv"],
)
def test_attachment_header_sanitizes_quotes_newlines_and_unicode(
    name: str,
) -> None:
    header = _attachment(name)
    header.encode("latin-1")
    assert "\r" not in header
    assert "\n" not in header
    plain = header.split('filename="')[1].split('"')[0]
    assert plain.isascii()
    assert unquote(header.split("filename*=UTF-8''")[1]) == name


@pytest.mark.parametrize("text", ["1e999999999", "1e-999999999"])
async def test_out_of_range_decimal_filter_returns_200_not_500(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any], text: str
) -> None:
    await scratch_db["decimal_values"].insert_one({"n": Decimal128("1.5")})
    client = await make_client(AdminConfig(key=KEY, mode=Mode.FULL))
    reply = await client.get("/c/decimal_values", params={"f": f"n|is|{text}"})
    assert reply.status_code == 200
