"""Feature tests for the inline field value distribution drawer in the Schema tab."""

from __future__ import annotations

import base64
import datetime as dt
import secrets
from collections.abc import Callable
from typing import Annotated, Any

import pytest
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.fields import Encrypted, Keys, Sensitive
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import OWNER
from tests.support.database import init_on

pytestmark = pytest.mark.feature

BASE_TIME = dt.datetime(2026, 6, 1, 12, 0, 0, tzinfo=dt.UTC)


class DistOrder(Document):
    total: float
    region: str
    placed_at: dt.datetime
    coupon: str | None = None

    class Settings:
        name = "dist_orders"


class DistProfile(BaseModel):
    city: str
    ssn: Sensitive[str]


class DistCustomer(Document):
    handle: str
    email: Sensitive[str]
    tax_id: Annotated[str, Encrypted()]
    profile: DistProfile

    class Settings:
        name = "dist_customers"


class DistVault(Document):
    secret_note: str

    class Settings:
        name = "dist_vault"


MODELS: tuple[type[Document], ...] = (DistOrder, DistCustomer, DistVault)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    keys = Keys(root=Sensitive(secrets.token_bytes(32)))
    await init_on(scratch_db, *MODELS, keys=keys, skip_indexes=True)
    return MODELS


@pytest.fixture
async def orders_data(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    # 10 orders:
    # total: 10, 20, 30, 40, 50, 60, 70, 80, 90, 100
    #   min=10, max=100, mean=55, p50=55, p95=95.5
    # region: 5 x "eu", 3 x "us", 2 x "apac" (3 distinct)
    # coupon: 4 strings ("SAVE10" x 3, "VIP" x 1), 3 explicit None, 3 missing
    docs: list[dict[str, Any]] = []
    regions = ["eu"] * 5 + ["us"] * 3 + ["apac"] * 2
    for i in range(10):
        row: dict[str, Any] = {
            "total": float((i + 1) * 10),
            "region": regions[i],
            "placed_at": BASE_TIME + dt.timedelta(days=i),
        }
        if i < 3:
            row["coupon"] = "SAVE10"
        elif i == 3:
            row["coupon"] = "VIP"
        elif i < 7:
            row["coupon"] = None
        # i in 7, 8, 9: coupon key omitted (missing)
        docs.append(row)
    await scratch_db["dist_orders"].insert_many(docs)
    return scratch_db


async def test_schema_page_wires_clickable_rows_to_distribution_endpoint(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get("/c/dist_orders/schema")
    assert response.status_code == 200
    html = response.text
    assert 'id="schema-field-drawer"' in html
    assert "/c/dist_orders/schema/field?path=total" in html
    assert "/c/dist_orders/schema/field?path=region" in html
    assert 'hx-target="#schema-field-drawer"' in html


async def test_numeric_field_distribution_shows_completeness_summary_and_top_values(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": "total"}
    )
    assert response.status_code == 200, response.text[:400]
    html = response.text
    # Completeness
    assert "total" in html
    assert "10 / 10" in html or "10 of 10" in html
    assert "100.0%" in html
    # Numeric summary: min=10, max=100, mean=55, p50=55, p95=95.5
    assert "10" in html
    assert "100" in html
    assert "55" in html
    assert "95.5" in html
    assert "p50" in html.lower() or "median" in html.lower()
    assert "p95" in html.lower()
    # Distinct count
    assert "10" in html
    assert "Values hidden" not in html


async def test_date_field_distribution_shows_date_summary(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": "placed_at"}
    )
    assert response.status_code == 200, response.text[:400]
    html = response.text
    assert "2026-06-01" in html
    assert "2026-06-10" in html
    assert "p50" in html.lower() or "median" in html.lower()
    assert "p95" in html.lower()


async def test_categorical_field_distribution_shows_distinct_and_top_values(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": "region"}
    )
    assert response.status_code == 200, response.text[:400]
    html = response.text
    assert "eu" in html
    assert "us" in html
    assert "apac" in html
    assert "50.0%" in html
    assert "30.0%" in html
    assert "20.0%" in html
    assert "3" in html
    assert 'class="bar"' in html


async def test_optional_field_distribution_reports_present_null_and_missing(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": "coupon"}
    )
    assert response.status_code == 200, response.text[:400]
    html = response.text
    # 7 present (70.0%), 3 null, 3 missing
    assert "70.0%" in html
    assert "SAVE10" in html
    assert "VIP" in html
    assert "null" in html.lower()
    assert "missing" in html.lower()


async def test_sensitive_and_encrypted_fields_never_leak_values(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
) -> None:
    secret_email = "alice-top-secret@example.invalid"
    secret_tax = "TAX-999-SECRET-42"
    secret_ssn = "SSN-000-11-2222"

    customer = DistCustomer(
        handle="alice",
        email=Sensitive(secret_email),
        tax_id=secret_tax,
        profile=DistProfile(city="Berlin", ssn=Sensitive(secret_ssn)),
    )
    await customer.insert()

    raw_doc = await scratch_db["dist_customers"].find_one({"handle": "alice"})
    assert raw_doc is not None
    raw_cipher = raw_doc["tax_id"]
    cipher_b64 = (
        base64.b64encode(bytes(raw_cipher)).decode("ascii")
        if isinstance(raw_cipher, bytes | bytearray)
        else str(raw_cipher)
    )

    client = await make_client()
    for protected_path in ("email", "tax_id", "profile.ssn", "profile"):
        response = await client.get(
            "/c/dist_customers/schema/field",
            params={"path": protected_path},
        )
        assert response.status_code == 200, (
            protected_path,
            response.text[:300],
        )
        html = response.text
        assert "Values hidden (Sensitive / Encrypted field)" in html, (
            protected_path
        )
        assert "100.0%" in html
        assert secret_email not in html
        assert secret_tax not in html
        assert secret_ssn not in html
        assert cipher_b64 not in html

    # Non-sensitive sibling field still works normally
    ok_resp = await client.get(
        "/c/dist_customers/schema/field", params={"path": "profile.city"}
    )
    assert ok_resp.status_code == 200
    assert "Berlin" in ok_resp.text
    assert "Values hidden" not in ok_resp.text


async def test_rbac_blocks_unauthorized_collection_field_distribution(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    make_client: Callable[..., Any],
    admin_models: tuple[type[Document], ...],
) -> None:
    await scratch_db["dist_vault"].insert_one(
        {"secret_note": "VAULT-SECRET-NEVER-LEAK"}
    )
    await scratch_db["dist_orders"].insert_one(
        {"total": 42.0, "region": "eu", "placed_at": BASE_TIME}
    )

    # Unauthenticated request is refused with 401
    anonymous = await make_client(signed_in=False)
    assert (
        await anonymous.get(
            "/c/dist_orders/schema/field", params={"path": "total"}
        )
    ).status_code == 401

    # Restricted principal cannot inspect excluded collection
    restricted = await make_embedded_client(
        models=list(admin_models),
        person=Principal(
            name=OWNER,
            user_id=OWNER,
            roles=(
                AccessRole(
                    name="orders-only",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("dist_vault"),),
                    rights=frozenset({Right.READ, Right.QUERY}),
                ),
            ),
        ),
    )
    denied = await restricted.get(
        "/c/dist_vault/schema/field", params={"path": "secret_note"}
    )
    assert denied.status_code == 404
    assert "VAULT-SECRET-NEVER-LEAK" not in denied.text

    allowed = await restricted.get(
        "/c/dist_orders/schema/field", params={"path": "total"}
    )
    assert allowed.status_code == 200
    assert "42" in allowed.text


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "$where",
        "$gt",
        "a.$b",
        ".leading",
        "trailing.",
        "a..b",
        "has space",
        "a;drop",
    ],
)
async def test_invalid_field_paths_rejected_with_400(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
    bad_path: str,
) -> None:
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": bad_path}
    )
    assert response.status_code == 400, (bad_path, response.status_code)


async def test_missing_path_param_rejected_with_400(
    make_client: Callable[..., Any],
    orders_data: AsyncDatabase[Any],
) -> None:
    client = await make_client()
    response = await client.get("/c/dist_orders/schema/field")
    assert response.status_code == 400


async def test_values_in_field_distribution_are_html_escaped(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    admin_models: tuple[type[Document], ...],
) -> None:
    await scratch_db["dist_orders"].insert_one(
        {
            "total": 1.0,
            "region": "<script>alert(1)</script>",
            "placed_at": BASE_TIME,
        }
    )
    client = await make_client()
    response = await client.get(
        "/c/dist_orders/schema/field", params={"path": "region"}
    )
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
