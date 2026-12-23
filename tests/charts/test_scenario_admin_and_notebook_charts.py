"""Admin saved-query charts, Notebook HTTP execution, credential scrubbing,
RBAC isolation, and cross-surface parity scenarios
(FC-35, FC-36, FC-47, FC-50, FC-51)."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from bson import Decimal128

from beanie import Document, charts
from beanie.exceptions import ChartError
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Principal,
    Right,
)
from beanie.platform.admin import AdminConfig, NotebookMode
from tests.support.admin import (
    KEY,
    csrf_from_html,
    open_admin_client,
    open_embedded_client,
)
from tests.support.database import (
    dsn_with_database,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import use_local_notebooks

pytestmark = pytest.mark.scenario

FIGURE_RE = re.compile(r'<figure class="bc"[^>]*data-beanie-chart="([^"]+)"')


class PublicMetric(Document):
    category: str
    seq: int
    total: Decimal

    class Settings:
        name = "public_metrics"


class PayrollRow(Document):
    employee: str
    salary: Decimal

    class Settings:
        name = "payroll"


def _query_params(
    collection: str,
    kind: str,
    x: str,
    y: str,
    fields: list[str],
) -> dict[str, str]:
    project: dict[str, int] = {"_id": 0, **{name: 1 for name in fields}}
    payload = {
        "collection": collection,
        "pipeline": [{"$project": project}],
        "show": {"as": kind, "x": x, "y": y},
    }
    return {"q": json.dumps(payload)}


def _empty_notebook_bytes(source: str) -> bytes:
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"beanie": {"format_version": 1, "title": "Scenario"}},
            "cells": [
                {
                    "cell_type": "code",
                    "id": "cell1",
                    "execution_count": None,
                    "metadata": {},
                    "source": source,
                    "outputs": [],
                }
            ],
        }
    ).encode("utf-8")


async def _run_notebook_cell(
    client: Any, source: str, notebook_url: str | None = None
) -> tuple[str, str, dict[str, Any]]:
    """Import (or reuse) a 1-cell notebook, enable output storage, run cell1, return (url, HTML, ipynb)."""
    home = await client.get("/")
    assert home.status_code == 200
    csrf_headers = {"X-CSRF-Token": csrf_from_html(home.text)}

    if notebook_url is None:
        imported = await client.post(
            "/notebook/import",
            files={
                "file": (
                    "scenario.ipynb",
                    _empty_notebook_bytes(source),
                    "application/json",
                )
            },
            headers=csrf_headers,
        )
        assert imported.status_code == 303, imported.text[:300]
        notebook_url = imported.headers["location"].split("?", 1)[0]

        keep_reply = await client.post(
            f"{notebook_url}/output",
            data={"keep": "on"},
            headers=csrf_headers,
        )
        assert keep_reply.status_code == 303, keep_reply.text[:300]

    run_reply = await client.post(
        f"{notebook_url}/cells/cell1/run",
        data={"code": source},
        headers=csrf_headers,
    )
    assert run_reply.status_code == 200, run_reply.text[:400]

    page = await client.get(notebook_url)
    assert page.status_code == 200

    exported = await client.get(f"{notebook_url}/export.ipynb")
    assert exported.status_code == 200
    return notebook_url, page.text, exported.json()


async def test_notebook_local_kernel_charts_redact_credentials_and_emit_plain_json(
    tmp_path: Path,
):
    """FC-35: Local notebook kernel chart.bar/line/hist redact URI credentials in JSON and HTML."""
    dsn = server_dsn()
    secret_pw = "s3cr3tPass"

    async with scratch_database("fc35_notebook") as db:
        await init_on(db, PublicMetric)
        nb_base = dsn_with_database(db.name)
        scheme, rest = nb_base.split("://", 1)
        cred_uri = f"{scheme}://user:{secret_pw}@{rest}"

        cell_code = "\n".join(
            [
                "import datetime as dt",
                "from bson import Decimal128",
                "rows = [",
                '    {"region": "EU", "day": dt.date(2026, 3, 1), "total": Decimal128("120.5")},',
                '    {"region": "US", "day": dt.date(2026, 3, 2), "total": Decimal128("240.0")},',
                "]",
                f'chart.bar(rows, x="region", y="total", title="URI {cred_uri}")',
                'chart.line(rows, x="day", y="total", title="Trend")',
                "chart.hist([1.0, 2.0, 2.0, 3.0, 4.0], bins=5)",
            ]
        )

        cfg = AdminConfig(
            key=KEY,
            notebook=NotebookMode.LOCAL,
            notebook_uri=cred_uri,
            notebook_folder=str(tmp_path),
            store_sensitive_outputs=True,
        )
        async with open_admin_client(
            db, cfg, uri=dsn, database_name=db.name
        ) as client:
            use_local_notebooks(client.app)
            _, html_page, ipynb = await _run_notebook_cell(client, cell_code)

            # Rendered HTML draws all three figures via beanie.charts
            kinds = FIGURE_RE.findall(html_page)
            assert kinds == ["bar", "line", "histogram"]
            # No secret password appears inside any rendered <figure>
            for fig in re.findall(
                r"<figure\b.*?</figure>", html_page, flags=re.DOTALL
            ):
                assert secret_pw not in fig
            assert "[login hidden]" in html_page

            # Exported notebook outputs hold plain JSON chart MIME, never raw HTML
            code_cell = next(
                c for c in ipynb["cells"] if c.get("id") == "cell1"
            )
            outputs = code_cell["outputs"]
            outputs_text = json.dumps(outputs)
            assert secret_pw not in outputs_text
            assert "[login hidden]" in outputs_text

            chart_outputs = [
                out
                for out in outputs
                if "application/vnd.beanie.chart+json" in out.get("data", {})
            ]
            assert len(chart_outputs) == 3
            for out in chart_outputs:
                assert "text/html" not in out["data"]


async def test_admin_saved_query_charts_static_assets_and_invalid_column_fallback():
    """FC-36: Saved-query bars/line, 200 static assets, and non-fatal invalid chart fallback."""
    async with scratch_database("fc36_admin_charts") as db:
        await init_on(db, PublicMetric)
        await PublicMetric.insert_many(
            [
                PublicMetric(category="books", seq=1, total=Decimal("10.5")),
                PublicMetric(category="games", seq=2, total=Decimal("25.0")),
            ]
        )

        # Check both local (key) and embedded modes
        async with open_admin_client(
            db, models=[PublicMetric]
        ) as local_client:
            for asset in ("beanie-charts.css", "beanie-charts.js"):
                resp = await local_client.get(f"/static/charts/{asset}")
                assert resp.status_code == 200

            bars = await local_client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "total",
                    ["category", "total"],
                ),
            )
            assert bars.status_code == 200
            assert 'data-beanie-chart="bar"' in bars.text
            assert "books" in bars.text

            line = await local_client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics", "line", "seq", "total", ["seq", "total"]
                ),
            )
            assert line.status_code == 200
            assert 'data-beanie-chart="line"' in line.text

            bad = await local_client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "category",
                    ["category", "total"],
                ),
            )
            assert bad.status_code == 200
            assert "data-beanie-chart" not in bad.text
            assert "cannot be drawn" in bad.text
            assert "books" in bad.text  # result table remains visible

        async with open_embedded_client(
            db, models=[PublicMetric]
        ) as embedded_client:
            bars_emb = await embedded_client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "total",
                    ["category", "total"],
                ),
            )
            assert bars_emb.status_code == 200
            assert 'data-beanie-chart="bar"' in bars_emb.text


async def test_admin_rbac_denies_payroll_chart_to_viewer_and_unauthenticated_client():
    """FC-47: Viewer allowed on public_metrics, denied 403 on payroll; unauthenticated gets 401."""
    async with scratch_database("fc47_rbac") as db:
        await init_on(db, PublicMetric, PayrollRow)
        await PublicMetric(
            category="open", seq=1, total=Decimal("5.0")
        ).insert()
        await PayrollRow(
            employee="ceo_secret_name", salary=Decimal("999999.0")
        ).insert()

        viewer = Principal(
            name="viewer_user",
            roles=(
                AccessRole(
                    name="viewer",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("public_metrics"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
        )

        async with open_embedded_client(
            db, models=[PublicMetric, PayrollRow], person=viewer
        ) as viewer_client:
            allowed = await viewer_client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "total",
                    ["category", "total"],
                ),
            )
            assert allowed.status_code == 200
            assert 'data-beanie-chart="bar"' in allowed.text

            denied = await viewer_client.get(
                "/c/payroll/query",
                params=_query_params(
                    "payroll",
                    "bars",
                    "employee",
                    "salary",
                    ["employee", "salary"],
                ),
            )
            assert denied.status_code in (403, 404)
            assert "ceo_secret_name" not in denied.text
            assert "999999" not in denied.text
            assert "data-beanie-chart" not in denied.text

        async with open_admin_client(
            db, models=[PublicMetric, PayrollRow], signed_in=False
        ) as anon_client:
            unauth = await anon_client.get(
                "/c/payroll/query",
                params=_query_params(
                    "payroll",
                    "bars",
                    "employee",
                    "salary",
                    ["employee", "salary"],
                ),
            )
            assert unauth.status_code in (401, 303)
            assert "ceo_secret_name" not in unauth.text
            assert "data-beanie-chart" not in unauth.text


async def test_notebook_and_direct_charts_parity_and_identical_limit_validation(
    tmp_path: Path,
):
    """FC-50: Direct beanie.charts and HTTP Notebook cell charts match on valid and over-limit data."""
    dsn = server_dsn()
    cell_code = "\n".join(
        [
            "import datetime as dt",
            "from bson import Decimal128",
            "rows = [",
            '    {"region": "EU", "day": dt.date(2026, 3, 1), "total": Decimal128("10.5")},',
            '    {"region": "US", "day": dt.date(2026, 3, 2), "total": Decimal128("20.25")},',
            "]",
            'chart.bar(rows, x="region", y="total", title="Rev")',
            'chart.line(rows, x="day", y="total", title="Daily")',
            "chart.hist([1.0, 2.0, 2.0, 3.0], bins=2)",
        ]
    )

    direct_rows = [
        {"region": "EU", "day": "2026-03-01", "total": Decimal128("10.5")},
        {"region": "US", "day": "2026-03-02", "total": Decimal128("20.25")},
    ]
    direct_bar = charts.bar(
        direct_rows, x="region", y="total", title="Rev"
    ).html(id="cmp")

    async with scratch_database("fc50_parity") as db:
        await init_on(db, PublicMetric)
        nb_uri = dsn_with_database(db.name)
        cfg = AdminConfig(
            key=KEY,
            notebook=NotebookMode.LOCAL,
            notebook_uri=nb_uri,
            notebook_folder=str(tmp_path),
            store_sensitive_outputs=True,
        )
        async with open_admin_client(
            db, cfg, uri=dsn, database_name=db.name
        ) as client:
            use_local_notebooks(client.app)
            nb_url, html_page, _ = await _run_notebook_cell(client, cell_code)
            assert FIGURE_RE.findall(html_page) == ["bar", "line", "histogram"]
            assert "10.5" in html_page
            assert "10.5" in direct_bar
            assert "20.25" in html_page
            assert "20.25" in direct_bar

            # Over-limit value (>1e15) is rejected by both direct beanie.charts and notebook kernel
            with pytest.raises(ChartError, match="scale the data first"):
                charts.bar([{"k": "a", "v": 1e16}], x="k", y="v")

            bad_code = 'chart.bar([{"k": "a", "v": 1e16}], x="k", y="v")'
            _, bad_page, bad_ipynb = await _run_notebook_cell(
                client, bad_code, notebook_url=nb_url
            )
            assert "data-beanie-chart" not in bad_page
            assert (
                "scale the data first" in bad_page
                or "scale the data first" in json.dumps(bad_ipynb)
            )


async def test_admin_saved_query_and_direct_charts_parity_valid_and_invalid():
    """FC-51: Direct charts.bar/line and Admin saved-query show produce matching markup and errors."""
    async with scratch_database("fc51_parity") as db:
        await init_on(db, PublicMetric)
        await PublicMetric.insert_many(
            [
                PublicMetric(category="alpha", seq=1, total=Decimal("10.5")),
                PublicMetric(category="beta", seq=2, total=Decimal("20.25")),
            ]
        )

        rows = [
            {"category": "alpha", "seq": 1, "total": Decimal128("10.5")},
            {"category": "beta", "seq": 2, "total": Decimal128("20.25")},
        ]
        direct_bar = charts.bar(
            rows, x="category", y="total", title="total by category"
        ).html(id="query-chart")
        direct_line = charts.line(
            rows, x="seq", y="total", title="total by seq"
        ).html(id="query-chart")

        async with open_admin_client(db, models=[PublicMetric]) as client:
            admin_bar = await client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "total",
                    ["category", "total"],
                ),
            )
            assert admin_bar.status_code == 200
            assert direct_bar in admin_bar.text

            admin_line = await client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics", "line", "seq", "total", ["seq", "total"]
                ),
            )
            assert admin_line.status_code == 200
            assert direct_line in admin_line.text

            # Invalid non-numeric y triggers the same ChartError reason on both surfaces
            with pytest.raises(ChartError) as direct_err:
                charts.bar(rows, x="category", y="category")
            assert "a chart needs numbers" in str(direct_err.value)

            admin_bad = await client.get(
                "/c/public_metrics/query",
                params=_query_params(
                    "public_metrics",
                    "bars",
                    "category",
                    "category",
                    ["category", "total"],
                ),
            )
            assert admin_bad.status_code == 200
            assert "a chart needs numbers" in admin_bad.text
            assert "data-beanie-chart" not in admin_bad.text
