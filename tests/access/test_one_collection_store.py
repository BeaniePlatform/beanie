"""One store of rules by collection (`CollectionRules`) for both doors. The
`[collections.NAME]` tables of the config file, `McpConfig(collections=...)`,
`AdminConfig(collections=...)` and `ModelAdmin(run_hooks=..., history_ttl=...)`
all fill the same entry, and a key given in two places is refused."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import click
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import AccessError
from beanie.executors import _admin_server, _mcp_server
from beanie.executors._config import read_config, shared_settings
from beanie.platform.access import Keep
from beanie.platform.access._collection_rules import (
    CollectionRules,
    merge_rules,
    read_collection_tables,
)
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.mcp import McpConfig
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("one_store") as database:
        yield database


class Parcel(Document):
    weight: int = 0

    class Settings:
        name = "store_parcels"


class Crate(Document):
    weight: int = 0

    class Settings:
        name = "store_crates"


FILE = """\
[policy]
history = true
history_ttl = "P30D"
max_limit = 50
select_prefixes = ["store_"]

[collections.store_parcels]
run_hooks = true
history_ttl = "P3D"
"""


def _settings(spec: Any, tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "settings.toml"
    path.write_text(FILE, encoding="utf-8")
    ctx = click.Context(click.Command("door"))
    read_config(ctx, str(path), spec)
    return shared_settings(ctx)


def test_both_commands_read_the_shared_settings_of_one_file_alike(
    tmp_path: Path,
) -> None:
    from_mcp = _settings(_mcp_server.CONFIG_SPEC, tmp_path)
    from_admin = _settings(_admin_server.CONFIG_SPEC, tmp_path)
    assert from_mcp == from_admin
    assert from_mcp["max_limit"] == 50
    assert from_mcp["history"] is True
    assert from_mcp["history_ttl"] == dt.timedelta(days=30)
    rules = from_mcp["collections"]["store_parcels"]
    assert rules.run_hooks is True
    assert rules.history_ttl == dt.timedelta(days=3)


def test_both_configs_are_made_from_the_same_settings(tmp_path: Path) -> None:
    settings = _settings(_mcp_server.CONFIG_SPEC, tmp_path)
    mcp = McpConfig(**settings)
    admin = AdminConfig(**settings)
    assert mcp.collections == admin.collections
    assert mcp.to_policy().max_limit == admin.to_policy().max_limit == 50


def test_a_file_that_says_nothing_leaves_the_defaults_to_the_config(
    tmp_path: Path,
) -> None:
    path = tmp_path / "empty.toml"
    path.write_text("", encoding="utf-8")
    ctx = click.Context(click.Command("door"))
    read_config(ctx, str(path), _admin_server.CONFIG_SPEC)
    assert "max_affected" not in shared_settings(ctx)
    assert AdminConfig(**shared_settings(ctx)).max_affected == 1000
    assert McpConfig(**shared_settings(ctx)).max_affected == 100


def test_the_panel_takes_run_hooks_from_the_config_table() -> None:
    config = AdminConfig(
        collections={"store_parcels": CollectionRules(run_hooks=True)}
    )
    state = AdminState(config)
    state.models = ModelCatalog.build([Parcel, Crate], {})
    assert state.rules()["store_parcels"].run_hooks is True
    assert "store_crates" not in state.rules()


def test_a_model_admin_fills_the_same_entry_the_config_has() -> None:
    class ParcelAdmin(ModelAdmin):
        run_hooks = True

    config = AdminConfig(
        collections=read_collection_tables(
            {"store_parcels": {"history_ttl": "P5D"}}
        )
    )
    state = AdminState(config)
    state.models = ModelCatalog.build([Parcel], {Parcel: ParcelAdmin})
    rules = state.rules()["store_parcels"]
    assert rules.run_hooks is True
    assert rules.history_ttl == dt.timedelta(days=5)


def test_a_model_admin_gives_the_span_of_its_model() -> None:
    class Short(ModelAdmin):
        history_ttl = dt.timedelta(days=3)

    class Forever(ModelAdmin):
        history_ttl = Keep.FOREVER

    state = AdminState(AdminConfig())
    state.models = ModelCatalog.build(
        [Parcel, Crate], {Parcel: Short, Crate: Forever}
    )
    assert state.rules()["store_parcels"].ttl() == dt.timedelta(days=3)
    assert state.rules()["store_crates"].ttl() is Keep.FOREVER


@pytest.mark.parametrize(
    "key, code, table",
    [
        ("run_hooks", True, {"run_hooks": True}),
        ("history_ttl", dt.timedelta(days=3), {"history_ttl": "P5D"}),
    ],
)
def test_a_key_set_in_the_code_and_in_the_config_is_refused(
    key: str, code: Any, table: dict[str, Any]
) -> None:
    class Both(ModelAdmin):
        pass

    setattr(Both, key, code)
    state = AdminState(
        AdminConfig(
            collections=read_collection_tables({"store_parcels": table})
        )
    )
    state.models = ModelCatalog.build([Parcel], {Parcel: Both})
    with pytest.raises(AccessError, match=key) as refused:
        state.rules()
    assert "store_parcels" in str(refused.value)
    assert refused.value.beanie_hint


def test_merge_keeps_the_other_keys_of_the_entry() -> None:
    configured = read_collection_tables(
        {"store_parcels": {"history_ttl": "P90D"}}
    )
    merged = merge_rules(
        configured, {"store_parcels": CollectionRules(run_hooks=True)}
    )
    assert merged["store_parcels"].run_hooks is True
    assert (
        merged["store_parcels"].history_ttl
        == configured["store_parcels"].history_ttl
    )


def test_merge_with_nothing_from_the_code_is_the_config() -> None:
    configured = {"store_parcels": CollectionRules(run_hooks=True)}
    assert merge_rules(configured, {}) == configured


async def test_the_panel_service_runs_hooks_where_the_config_says(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Parcel, Crate)
    state = AdminState(
        AdminConfig(
            collections={"store_parcels": CollectionRules(run_hooks=True)}
        ),
        database=scratch_db,
    )
    state.models = ModelCatalog.build([Parcel, Crate], {})
    service = await state.ensure()
    assert service is not None
    assert service.run_hooks == frozenset({"store_parcels"})
