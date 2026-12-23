"""Feature tests for typed AdminConfig and `beanie admin` `[policy]` config keys."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
import pytest
from pydantic import ConfigDict, ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._rights_patterns import Name
from beanie.executors import _admin_server
from beanie.executors._config import config_value, read_config
from beanie.platform.admin import AdminConfig
from tests.support.admin import KEY
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class AuditLogRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "audit_log"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class InvRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "inv_2026"


class InvSecretRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "inv_secret"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    AuditLogRow,
    CustomersRow,
    InvRow,
    InvSecretRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


def _load_admin_toml(tmp_path: Path, text: str) -> click.Context:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    ctx = click.Context(_admin_server.admin_command)
    read_config(ctx, str(path), _admin_server.CONFIG_SPEC)
    return ctx


def test_admin_config_uses_select_and_exclude_keys_and_refuses_allow_deny() -> (
    None
):
    cfg = AdminConfig(
        key=KEY,
        select_names=("orders",),
        select_prefixes=("inv_",),
        exclude_names=("inv_secret",),
        exclude_prefixes=("audit_",),
    )
    assert cfg.select_names == ("orders",)
    assert cfg.select_prefixes == ("inv_",)
    assert cfg.exclude_names == ("inv_secret",)
    assert cfg.exclude_prefixes == ("audit_",)

    with pytest.raises(ValidationError, match="allow"):
        AdminConfig(key=KEY, **{"allow": (Name("orders"),)})
    with pytest.raises(ValidationError, match="deny"):
        AdminConfig(key=KEY, **{"deny": (Name("audit"),)})
    with pytest.raises(ValidationError, match="select_names"):
        AdminConfig(key=KEY, select_names=("",))
    with pytest.raises(ValidationError, match="select_prefixes"):
        AdminConfig(key=KEY, select_prefixes=("",))
    with pytest.raises(ValidationError, match="exclude_names"):
        AdminConfig(key=KEY, exclude_names=("",))
    with pytest.raises(ValidationError, match="exclude_prefixes"):
        AdminConfig(key=KEY, exclude_prefixes=("",))


async def test_admin_policy_honors_select_and_exclude_keys(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await scratch_db["orders"].insert_one({"_id": "o1", "total": 10})
    await scratch_db["inv_2026"].insert_one({"_id": "i1", "total": 20})
    await scratch_db["inv_secret"].insert_one({"_id": "s1", "total": 30})
    await scratch_db["audit_log"].insert_one({"_id": "a1", "event": "x"})
    await scratch_db["customers"].insert_one({"_id": "c1", "name": "ann"})

    client = await make_client(
        AdminConfig(
            key=KEY,
            select_names=("orders",),
            select_prefixes=("inv_",),
            exclude_names=("inv_secret",),
            exclude_prefixes=("audit_",),
        )
    )
    home = await client.get("/")
    assert home.status_code == 200
    assert "orders" in home.text
    assert "inv_2026" in home.text
    assert "inv_secret" not in home.text
    assert "audit_log" not in home.text
    assert "customers" not in home.text
    assert (await client.get("/c/inv_secret")).status_code in (403, 404)
    assert (await client.get("/c/audit_log")).status_code in (403, 404)
    assert (await client.get("/c/customers")).status_code in (403, 404)


async def test_admin_policy_exclude_only_keeps_all_other_collections_visible(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    await scratch_db["orders"].insert_one({"_id": "o1", "total": 10})
    await scratch_db["customers"].insert_one({"_id": "c1", "name": "ann"})
    await scratch_db["inv_secret"].insert_one({"_id": "s1", "total": 30})
    await scratch_db["audit_log"].insert_one({"_id": "a1", "event": "x"})

    client = await make_client(
        AdminConfig(
            key=KEY,
            exclude_names=("inv_secret",),
            exclude_prefixes=("audit_",),
        )
    )
    home = await client.get("/")
    assert home.status_code == 200
    assert "orders" in home.text
    assert "customers" in home.text
    assert "inv_secret" not in home.text
    assert "audit_log" not in home.text
    assert (await client.get("/c/orders")).status_code == 200
    assert (await client.get("/c/inv_secret")).status_code in (403, 404)
    assert (await client.get("/c/audit_log")).status_code in (403, 404)


def test_admin_toml_policy_select_and_exclude_keys_and_refuses_old_allow_deny(
    tmp_path: Path,
) -> None:
    ctx = _load_admin_toml(
        tmp_path,
        "[policy]\n"
        'select_names = ["orders"]\n'
        'select_prefixes = ["inv_"]\n'
        'exclude_names = ["inv_secret"]\n'
        'exclude_prefixes = ["audit_"]\n',
    )
    assert config_value(ctx, "select_names") == ("orders",)
    assert config_value(ctx, "select_prefixes") == ("inv_",)
    assert config_value(ctx, "exclude_names") == ("inv_secret",)
    assert config_value(ctx, "exclude_prefixes") == ("audit_",)

    for old_toml in (
        '[policy]\nallow = [{name = "orders"}]\n',
        '[policy]\ndeny = [{name = "audit"}]\n',
    ):
        with pytest.raises(click.ClickException, match="is not a setting"):
            _load_admin_toml(tmp_path, old_toml)
