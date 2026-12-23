"""BEANI-2348 S4 (decision 1042 A): `history_ttl` is `timedelta | Keep`
in Python and ISO 8601 (`"P365D"`) or `"forever"` in TOML, with the custom
`"365d"`/`"12w"`/`"off"` parser and regex deleted so Pydantic parses natively.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import AccessError, ModelAdminError
from beanie.executors import _admin_server
from beanie.executors._config import read_config, shared_settings
from beanie.executors.cli import cli
from beanie.platform.access import Keep
from beanie.platform.access import _journal as journal_mod
from beanie.platform.access._collection_rules import (
    CollectionRules,
    read_collection_tables,
)
from beanie.platform.access._journal import (
    DEFAULT_TTL,
    Journal,
    journal_collection,
)
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog
from beanie.platform.mcp._runtime import McpConfig
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"


class Invoice(Document):
    total: int = 0


class AuditRecord(Document):
    note: str = ""


# -------------------------------------------------------------- Keep enum


def test_keep_enum_members_and_public_module() -> None:
    assert issubclass(Keep, StrEnum)
    assert [(m.name, m.value) for m in Keep] == [("FOREVER", "forever")]
    assert Keep.FOREVER == "forever"
    assert Keep.__module__ == "beanie.platform.access"


def test_custom_ttl_parser_and_regex_are_deleted() -> None:
    assert not hasattr(journal_mod, "parse_ttl")
    assert not hasattr(journal_mod, "_TTL")
    assert not hasattr(journal_mod, "FOREVER")
    assert dt.timedelta(days=365) == DEFAULT_TTL


# -------------------------------------------------------------- Python configs


def test_admin_config_history_ttl_accepts_timedelta_and_keep_forever() -> None:
    assert AdminConfig().history_ttl == dt.timedelta(days=365)
    assert AdminConfig(history_ttl=dt.timedelta(days=30)).history_ttl == (
        dt.timedelta(days=30)
    )
    assert AdminConfig(history_ttl=dt.timedelta(hours=12)).history_ttl == (
        dt.timedelta(hours=12)
    )
    assert AdminConfig(history_ttl=Keep.FOREVER).history_ttl is Keep.FOREVER


@pytest.mark.parametrize(
    "bad",
    [
        "365d",
        "12w",
        "off",
        "P365D",
        "forever",
        dt.timedelta(0),
        dt.timedelta(days=-1),
        365,
        True,
        None,
    ],
)
def test_admin_config_history_ttl_refuses_strings_and_non_positive(
    bad: Any,
) -> None:
    with pytest.raises(ValidationError, match="history_ttl"):
        AdminConfig(history_ttl=bad)


def test_mcp_config_history_ttl_accepts_timedelta_and_keep_forever() -> None:
    assert McpConfig().history_ttl == dt.timedelta(days=365)
    assert McpConfig(history_ttl=dt.timedelta(days=90)).history_ttl == (
        dt.timedelta(days=90)
    )
    assert McpConfig(history_ttl=Keep.FOREVER).history_ttl is Keep.FOREVER


@pytest.mark.parametrize(
    "bad",
    [
        "365d",
        "12w",
        "off",
        "P365D",
        "forever",
        dt.timedelta(0),
        dt.timedelta(days=-5),
        None,
    ],
)
def test_mcp_config_history_ttl_refuses_strings_and_non_positive(
    bad: Any,
) -> None:
    with pytest.raises(ValidationError, match="history_ttl"):
        McpConfig(history_ttl=bad)


def test_collection_rules_history_ttl_typed_and_strict() -> None:
    assert CollectionRules().history_ttl is None
    assert CollectionRules().ttl() is None

    span = CollectionRules(history_ttl=dt.timedelta(days=7))
    assert span.history_ttl == dt.timedelta(days=7)
    assert span.ttl() == dt.timedelta(days=7)

    forever = CollectionRules(history_ttl=Keep.FOREVER)
    assert forever.history_ttl is Keep.FOREVER
    assert forever.ttl() is Keep.FOREVER

    for bad in (
        "365d",
        "12w",
        "off",
        "P365D",
        "forever",
        dt.timedelta(0),
        dt.timedelta(days=-1),
        365,
        True,
    ):
        bad_val: Any = bad
        with pytest.raises(ValidationError, match="history_ttl"):
            CollectionRules(history_ttl=bad_val)


def test_model_admin_history_ttl_accepts_timedelta_and_keep_forever() -> None:
    class ShortInvoice(ModelAdmin):
        history_ttl = dt.timedelta(days=14)

    class ForeverAudit(ModelAdmin):
        history_ttl = Keep.FOREVER

    state = AdminState(AdminConfig())
    state.models = ModelCatalog.build(
        [Invoice, AuditRecord],
        {Invoice: ShortInvoice, AuditRecord: ForeverAudit},
    )
    assert state.rules()["Invoice"].ttl() == dt.timedelta(days=14)
    assert state.rules()["AuditRecord"].ttl() is Keep.FOREVER


@pytest.mark.parametrize(
    "bad",
    [
        "365d",
        "12w",
        "off",
        "P30D",
        "forever",
        dt.timedelta(0),
        dt.timedelta(days=-3),
    ],
)
def test_model_admin_history_ttl_refuses_strings_and_non_positive_with_hint(
    bad: Any,
) -> None:
    class BrokenAdmin(ModelAdmin):
        history_ttl = bad

    with pytest.raises(ModelAdminError, match="history_ttl") as caught:
        ModelCatalog.build([Invoice], {Invoice: BrokenAdmin})
    assert caught.value.beanie_hint is not None
    assert "Keep.FOREVER" in caught.value.beanie_hint


# -------------------------------------------------------------- TOML / CLI


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("P365D", dt.timedelta(days=365)),
        ("P12W", dt.timedelta(days=84)),
        ("PT1H", dt.timedelta(hours=1)),
        ("forever", Keep.FOREVER),
    ],
)
def test_toml_history_settings_parses_iso_8601_and_forever(
    tmp_path: Path, raw: str, expected: dt.timedelta | Keep
) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text(f'[policy]\nhistory_ttl = "{raw}"\n', encoding="utf-8")
    ctx = click.Context(click.Command("admin"))
    read_config(ctx, str(cfg), _admin_server.CONFIG_SPEC)
    assert shared_settings(ctx)["history_ttl"] == expected


@pytest.mark.parametrize("raw", ["12w", "off", "P0D", "-P1D", "soon", ""])
def test_toml_history_settings_refuses_legacy_and_invalid_with_hint(
    tmp_path: Path, raw: str
) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text(f'[policy]\nhistory_ttl = "{raw}"\n', encoding="utf-8")
    ctx = click.Context(click.Command("admin"))
    read_config(ctx, str(cfg), _admin_server.CONFIG_SPEC)
    with pytest.raises(click.ClickException) as caught:
        shared_settings(ctx)
    text = str(caught.value)
    assert "P365D" in text
    assert "forever" in text


def test_toml_collection_tables_parse_iso_8601_and_forever() -> None:
    rules = read_collection_tables(
        {
            "orders": {"history_ttl": "P30D"},
            "ledger": {"history_ttl": "forever"},
        }
    )
    assert rules["orders"].ttl() == dt.timedelta(days=30)
    assert rules["ledger"].ttl() is Keep.FOREVER


@pytest.mark.parametrize("bad", ["off", "12w", "P0D", "-P2D", 30, True])
def test_toml_collection_tables_refuse_invalid_history_ttl_with_hint(
    bad: Any,
) -> None:
    with pytest.raises(AccessError, match="history_ttl") as caught:
        read_collection_tables({"orders": {"history_ttl": bad}})
    assert caught.value.beanie_hint is not None
    assert "P365D" in caught.value.beanie_hint
    assert "forever" in caught.value.beanie_hint


def test_history_retain_cli_help_and_rejection_use_iso_and_forever() -> None:
    help_res = CliRunner().invoke(
        cli, ["admin", "history", "retain", "--help"]
    )
    assert help_res.exit_code == 0
    assert "P90D" in help_res.output or "P365D" in help_res.output
    assert "forever" in help_res.output
    for bad in ("off", "12w", "P0D"):
        res = CliRunner().invoke(
            cli, ["admin", "history", "retain", "--ttl", bad]
        )
        assert res.exit_code != 0
        assert "P365D" in res.output
        assert "forever" in res.output


# -------------------------------------------------------------- Journal runtime


async def test_journal_keep_forever_writes_no_expiry() -> None:
    async with scratch_database("acc_keep_ever") as db:
        journal = Journal(db, ttl=Keep.FOREVER)
        entry = await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row.get("expires_at") is None


async def test_journal_per_collection_keep_forever_overrides_global_ttl() -> (
    None
):
    async with scratch_database("acc_keep_col") as db:
        journal = Journal(
            db,
            ttl=dt.timedelta(days=10),
            ttl_of=lambda col: Keep.FOREVER if col == "ledger" else None,
        )
        one = await journal.begin(
            action="update", collection="ledger", doc_ids=[], detail={}
        )
        two = await journal.begin(
            action="update", collection="orders", doc_ids=[], detail={}
        )
        ledger = await db[journal_collection(STORE)].find_one({"_id": one})
        order = await db[journal_collection(STORE)].find_one({"_id": two})
        assert ledger is not None
        assert order is not None
        assert ledger.get("expires_at") is None
        assert order["expires_at"] - order["at"] == dt.timedelta(days=10)
