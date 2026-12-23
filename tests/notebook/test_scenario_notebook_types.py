"""Scenario tests for notebook Data & Type Matrix: non-ObjectId _id, rich types, nulls, alias/exclude, DataFrames."""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from bson import Decimal128
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.notebook import NotebookLimits
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.notebook_runner import (
    LocalNotebooks,
    cell_by_column,
    container_worker,
    find_table,
    local_module,
    run_worker_cell,
)

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_types") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


async def test_int_and_str_id_models_render_across_local_and_container_kernels(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-14: Non-ObjectId int (_id=42) and str (_id='sku-01.v2') render cleanly in ODM, raw, aggregate."""
    source = (
        "from beanie import Document\n\n"
        "class IntIdDoc(Document):\n"
        "    id: int\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "int_id_docs"\n\n'
        "class StrIdDoc(Document):\n"
        "    id: str\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "str_id_docs"\n'
    )
    await notebook_db["int_id_docs"].insert_one({"_id": 42, "name": "Answer"})
    await notebook_db["str_id_docs"].insert_one(
        {"_id": "sku-01.v2", "name": "Widget"}
    )
    module_name = "nb_scenario_non_oid_models"

    checks = [
        ("await IntIdDoc.find().to_list()", "42", "int"),
        ("await IntIdDoc.find().raw().to_list()", "42", "int"),
        ('await IntIdDoc.aggregate([{"$match": {}}]).to_list()', "42", "int"),
        ("await StrIdDoc.find().to_list()", "sku-01.v2", "string"),
        ("await StrIdDoc.find().raw().to_list()", "sku-01.v2", "string"),
        (
            'await StrIdDoc.aggregate([{"$match": {}}]).to_list()',
            "sku-01.v2",
            "string",
        ),
    ]

    # Local kernel
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Non-OID Check")
            for code, expected_text, expected_kind in checks:
                cell = book.add_cell()
                book.set_code(cell.id, code)
                ran = await book.run(cell.id)
                assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
                table = find_table(ran.outputs)
                id_cell = cell_by_column(table, 0, "_id")
                assert id_cell["text"] == expected_text
                assert id_cell["kind"] == expected_kind
        finally:
            await notebooks.close()

    # Container kernel
    rights = RightsProfile(
        held={
            "int_id_docs": frozenset({Right.READ, Right.QUERY}),
            "str_id_docs": frozenset({Right.READ, Right.QUERY}),
        },
        sensitive={"int_id_docs": False, "str_id_docs": False},
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        for idx, (code, expected_text, expected_kind) in enumerate(
            checks, start=1
        ):
            done = await run_worker_cell(parent, reader, idx, f"q-{idx}", code)
            assert done.params["status"] == protocol.CellStatus.OK, done.params
            table = find_table(done.params["outputs"])
            id_cell = cell_by_column(table, 0, "_id")
            assert id_cell["text"] == expected_text
            assert id_cell["kind"] == expected_kind


async def test_rich_types_render_in_tables_and_chart_accepts_decimal_and_datetime(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-15: str, int, float, bool, Decimal, aware/naive datetime, Enum, list, dict, BaseModel, and charts."""
    source = (
        "from datetime import datetime\n"
        "from decimal import Decimal\n"
        "from enum import IntEnum, StrEnum\n"
        "from typing import Any\n"
        "from pydantic import BaseModel\n"
        "from beanie import Document\n\n"
        "class StatusCode(StrEnum):\n"
        '    ACTIVE = "active"\n\n'
        "class PriorityRank(IntEnum):\n"
        "    HIGH = 1\n\n"
        "class AddressPart(BaseModel):\n"
        "    city: str\n"
        "    postal: str\n\n"
        "class RichTypesDoc(Document):\n"
        "    label: str\n"
        "    count: int\n"
        "    ratio: float\n"
        "    active: bool\n"
        "    amount: Decimal\n"
        "    aware_at: datetime\n"
        "    naive_at: datetime\n"
        "    status: StatusCode\n"
        "    rank: PriorityRank\n"
        "    tags: list[str]\n"
        "    meta: dict[str, Any]\n"
        "    address: AddressPart\n\n"
        "    class Settings:\n"
        '        name = "rich_types_docs"\n'
    )
    aware_dt = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
    naive_dt = datetime(2026, 6, 15, 12, 30, 0)
    await notebook_db["rich_types_docs"].insert_one(
        {
            "label": "Alpha",
            "count": 7,
            "ratio": 1.25,
            "active": True,
            "amount": Decimal128(Decimal("12345.678901")),
            "aware_at": aware_dt,
            "naive_at": naive_dt,
            "status": "active",
            "rank": 1,
            "tags": ["a", "b"],
            "meta": {"k": "v", "n": 2},
            "address": {"city": "Berlin", "postal": "10115"},
        }
    )
    module_name = "nb_scenario_rich_types"
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Rich Types")

            for query in (
                "await RichTypesDoc.find().to_list()",
                "await RichTypesDoc.find().raw().to_list()",
                'await RichTypesDoc.aggregate([{"$match": {}}]).to_list()',
            ):
                cell = book.add_cell()
                book.set_code(cell.id, query)
                ran = await book.run(cell.id)
                assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
                table = find_table(ran.outputs)
                assert (
                    cell_by_column(table, 0, "amount")["text"]
                    == "12345.678901"
                )
                assert cell_by_column(table, 0, "active")["text"] == "true"
                assert (
                    "2026-06-15"
                    in cell_by_column(table, 0, "aware_at")["text"]
                )
                assert (
                    "2026-06-15"
                    in cell_by_column(table, 0, "naive_at")["text"]
                )
                assert cell_by_column(table, 0, "status")["text"] == "active"
                assert cell_by_column(table, 0, "rank")["text"] == "1"
                assert cell_by_column(table, 0, "tags")["text"] == "[2]"
                assert "2 keys" in cell_by_column(table, 0, "meta")["text"]
                assert "2 keys" in cell_by_column(table, 0, "address")["text"]

            # Chart Decimal and datetime values cleanly
            chart_cell = book.add_cell()
            book.set_code(
                chart_cell.id,
                "rows = await RichTypesDoc.find().to_list()\n"
                "chart.bar({r.label: r.amount for r in rows})\n"
                'chart.line(rows, x="aware_at", y="amount")\n',
            )
            ran_chart = await book.run(chart_cell.id)
            assert ran_chart.status == "ok", (
                ran_chart.error,
                ran_chart.note,
                ran_chart.outputs,
            )
            charts = [
                item
                for item in ran_chart.outputs
                if item.get("type") == "chart"
            ]
            assert len(charts) == 2
            assert charts[0]["kind"] == "bar"
            assert charts[1]["kind"] == "line"
            assert charts[0]["columns"]["value"] == [
                pytest.approx(12345.678901)
            ]
            assert "2026-06-15" in charts[1]["columns"]["aware_at"][0]
        finally:
            await notebooks.close()


async def test_keep_nulls_drop_nulls_and_chart_line_none_gap(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-16: keep_nulls=True vs False, ODM clear to None, absent keys render as null, chart.line None gap."""
    source = (
        "from typing import Optional\n"
        "from beanie import Document\n\n"
        "class KeepNullsDoc(Document):\n"
        "    label: str\n"
        "    note: Optional[str] = None\n"
        "    score: Optional[int] = None\n\n"
        "    class Settings:\n"
        '        name = "keep_nulls_docs"\n'
        "        keep_nulls = True\n\n"
        "class DropNullsDoc(Document):\n"
        "    label: str\n"
        "    note: Optional[str] = None\n"
        "    score: Optional[int] = None\n\n"
        "    class Settings:\n"
        '        name = "drop_nulls_docs"\n'
        "        keep_nulls = False\n"
    )
    module_name = "nb_scenario_nulls"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.KeepNullsDoc, mod.DropNullsDoc)

        # Seed non-null docs via ODM, then clear fields back to None and save()
        await mod.KeepNullsDoc(label="first", note="hi", score=10).insert()
        keep_cleared = await mod.KeepNullsDoc(
            label="second", note="was-set", score=20
        ).insert()
        keep_cleared.note = None
        keep_cleared.score = None
        await keep_cleared.save()
        await notebook_db["keep_nulls_docs"].insert_one({"label": "third"})

        await mod.DropNullsDoc(label="first", note="hi", score=10).insert()
        drop_cleared = await mod.DropNullsDoc(
            label="second", note="was-set", score=20
        ).insert()
        drop_cleared.note = None
        drop_cleared.score = None
        await drop_cleared.save()
        await notebook_db["drop_nulls_docs"].insert_one(
            {"label": "third", "score": 30}
        )

        # Verify actual DB storage distinguishes keep_nulls=True vs keep_nulls=False
        raw_keep = await notebook_db["keep_nulls_docs"].find_one(
            {"label": "second"}
        )
        raw_drop = await notebook_db["drop_nulls_docs"].find_one(
            {"label": "second"}
        )
        assert raw_keep is not None
        assert "note" in raw_keep
        assert raw_keep["note"] is None
        assert raw_drop is not None
        assert "note" not in raw_drop
        assert "score" not in raw_drop

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Nulls Check")

            for code in (
                "await KeepNullsDoc.find().to_list()",
                "await KeepNullsDoc.find().raw().to_list()",
                "await DropNullsDoc.find().to_list()",
                "await DropNullsDoc.find().raw().to_list()",
            ):
                cell = book.add_cell()
                book.set_code(cell.id, code)
                ran = await book.run(cell.id)
                assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
                table = find_table(ran.outputs)
                # Row index 1 (cleared via ODM save) and row index 2 (absent keys) render as null
                assert cell_by_column(table, 1, "note")["kind"] == "null"
                assert cell_by_column(table, 1, "score")["kind"] == "null"
                assert cell_by_column(table, 2, "note")["kind"] == "null"

            # chart.line treats None as a gap rather than crashing or plotting 0
            chart_cell = book.add_cell()
            book.set_code(
                chart_cell.id,
                "rows = await DropNullsDoc.find().to_list()\n"
                'chart.line(rows, x="label", y="score")\n',
            )
            ran_chart = await book.run(chart_cell.id)
            assert ran_chart.status == "ok", (
                ran_chart.error,
                ran_chart.note,
                ran_chart.outputs,
            )
            charts = [
                item
                for item in ran_chart.outputs
                if item.get("type") == "chart"
            ]
            assert len(charts) == 1
            assert charts[0]["kind"] == "line"
            assert charts[0]["columns"]["score"] == [10, None, 30]
        finally:
            await notebooks.close()


async def test_alias_and_exclude_fields_in_notebook_tables(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-22: Field(alias='unitPrice') uses alias column; Field(exclude=True) is omitted."""
    source = (
        "from pydantic import Field\n"
        "from beanie import Document\n\n"
        "class Product(Document):\n"
        '    unit_price: int = Field(alias="unitPrice")\n'
        '    internal_calc: str = Field(default="secret-calc", exclude=True)\n\n'
        "    class Settings:\n"
        '        name = "products"\n'
    )
    await notebook_db["products"].insert_one({"unitPrice": 250})
    module_name = "nb_scenario_alias_products"
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Alias Check")
            for code in (
                "await Product.find().to_list()",
                "await Product.find().raw().to_list()",
            ):
                cell = book.add_cell()
                book.set_code(cell.id, code)
                ran = await book.run(cell.id)
                assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
                table = find_table(ran.outputs)
                assert "unitPrice" in table["columns"]
                assert "internal_calc" not in table["columns"]
                assert cell_by_column(table, 0, "unitPrice")["text"] == "250"
        finally:
            await notebooks.close()


async def test_pandas_and_polars_dataframes_render_capped_tables_and_charts(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-25: pandas & polars DataFrames render as capped tables and feed chart.bar/line/hist."""
    source = (
        "from beanie import Document\n\n"
        "class MetricRow(Document):\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "metric_rows"\n'
    )
    module_name = "nb_scenario_dataframe_models"
    limits = NotebookLimits(max_rows=3)
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name], limits=limits
        )
        try:
            book = notebooks.create("owner", "DataFrames")

            # pandas DataFrame capped at max_rows=3
            pd_cell = book.add_cell()
            book.set_code(
                pd_cell.id,
                "import pandas as pd\n"
                'df = pd.DataFrame({"city": ["A", "B", "C", "D", "E"], "sales": [10, 20, 30, 40, 50]})\n'
                "df\n",
            )
            ran_pd = await book.run(pd_cell.id)
            assert ran_pd.status == "ok", (
                ran_pd.error,
                ran_pd.note,
                ran_pd.outputs,
            )
            pd_table = find_table(ran_pd.outputs)
            assert pd_table["columns"] == ["city", "sales"]
            assert len(pd_table["rows"]) == 3
            assert pd_table["truncated"] is True

            # pandas DataFrame/Series into charts
            pd_chart = book.add_cell()
            book.set_code(
                pd_chart.id,
                'chart.bar(df, x="city", y="sales")\n'
                'chart.line(df, x="city", y="sales")\n'
                'chart.hist(df["sales"], bins=2)\n',
            )
            ran_pd_chart = await book.run(pd_chart.id)
            assert ran_pd_chart.status == "ok", (
                ran_pd_chart.error,
                ran_pd_chart.note,
                ran_pd_chart.outputs,
            )
            charts = [
                item
                for item in ran_pd_chart.outputs
                if item.get("type") == "chart"
            ]
            assert [c["kind"] for c in charts] == ["bar", "line", "hist"]

            # polars DataFrame capped at max_rows=3
            pl_cell = book.add_cell()
            book.set_code(
                pl_cell.id,
                "import polars as pl\n"
                'pdf = pl.DataFrame({"region": ["N", "S", "E", "W", "C"], "rev": [5, 15, 25, 35, 45]})\n'
                "pdf\n",
            )
            ran_pl = await book.run(pl_cell.id)
            assert ran_pl.status == "ok", (
                ran_pl.error,
                ran_pl.note,
                ran_pl.outputs,
            )
            pl_table = find_table(ran_pl.outputs)
            assert pl_table["columns"] == ["region", "rev"]
            assert len(pl_table["rows"]) == 3
            assert pl_table["truncated"] is True

            # polars DataFrame into charts
            pl_chart = book.add_cell()
            book.set_code(
                pl_chart.id,
                'chart.bar(pdf, x="region", y="rev")\n'
                'chart.line(pdf, x="region", y="rev")\n'
                'chart.hist(pdf["rev"], bins=2)\n',
            )
            ran_pl_chart = await book.run(pl_chart.id)
            assert ran_pl_chart.status == "ok", (
                ran_pl_chart.error,
                ran_pl_chart.note,
                ran_pl_chart.outputs,
            )
            pl_charts = [
                item
                for item in ran_pl_chart.outputs
                if item.get("type") == "chart"
            ]
            assert [c["kind"] for c in pl_charts] == ["bar", "line", "hist"]
        finally:
            await notebooks.close()


async def test_objectid_and_decimal_cell_kinds_render_across_local_and_container_kernels(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-12: ObjectId _id (kind='id') and Decimal (kind='dec') render cleanly in local & container kernels."""
    source = (
        "from decimal import Decimal\n"
        "from beanie import Document\n\n"
        "class OidDoc(Document):\n"
        "    title: str\n"
        "    amount: Decimal\n\n"
        "    class Settings:\n"
        '        name = "oid_docs"\n'
    )
    module_name = "nb_scenario_oid_dec_docs"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.OidDoc)
        inserted = await mod.OidDoc(
            title="Ledger", amount=Decimal("19.95")
        ).insert()
        expected_oid = str(inserted.id)
        assert len(expected_oid) == 24

        queries = [
            "await OidDoc.find().to_list()",
            "await OidDoc.find().raw().to_list()",
            'await OidDoc.aggregate([{"$match": {}}]).to_list()',
        ]

        # 1. Local kernel (passes through clean_table / clean_cell in _notebooks.py)
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "ObjectId and Decimal")
            for code in queries:
                cell = book.add_cell()
                book.set_code(cell.id, code)
                ran = await book.run(cell.id)
                assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
                table = find_table(ran.outputs)
                id_cell = cell_by_column(table, 0, "_id")
                assert id_cell["text"] == expected_oid
                assert id_cell["kind"] == "id"
                dec_cell = cell_by_column(table, 0, "amount")
                assert dec_cell["text"] == "19.95"
                assert dec_cell["kind"] == "dec"
        finally:
            await notebooks.close()

    # 2. Container kernel
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"oid_docs": frozenset({Right.READ, Right.QUERY})},
        sensitive={"oid_docs": False},
    )
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        for idx, code in enumerate(queries, start=1):
            done = await run_worker_cell(parent, reader, idx, f"c{idx}", code)
            assert done.params["status"] == "ok", done.params
            table = find_table(done.params["outputs"])
            id_cell = cell_by_column(table, 0, "_id")
            assert id_cell["text"] == expected_oid
            assert id_cell["kind"] == "id"
            dec_cell = cell_by_column(table, 0, "amount")
            assert dec_cell["text"] == "19.95"
            assert dec_cell["kind"] == "dec"
