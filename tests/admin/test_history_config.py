"""Unit tests for history_ttl configuration in AdminConfig and ModelAdmin."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import AccessError, ModelAdminError
from beanie.platform.access import Keep
from beanie.platform.access._collection_rules import read_collection_tables
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog

pytestmark = pytest.mark.unit


class Ledger(Document):
    amount: int = 0


class Note(Document):
    revision: int = 0


def build_state(
    admins: Mapping[type[Document], type[ModelAdmin]],
) -> AdminState:
    state = AdminState(AdminConfig())
    state.models = ModelCatalog.build([Ledger, Note], admins)
    return state


def test_a_model_has_its_own_span_or_forever() -> None:
    class Short(ModelAdmin):
        history_ttl = dt.timedelta(days=3)

    class ForeverAdmin(ModelAdmin):
        history_ttl = Keep.FOREVER

    admins = build_state({Note: Short, Ledger: ForeverAdmin})
    assert admins.rules()["Note"].ttl() == dt.timedelta(days=3)
    assert admins.rules()["Ledger"].ttl() is Keep.FOREVER


def test_a_model_without_the_option_uses_the_global_value() -> None:
    admins = build_state({})
    assert "Note" not in admins.rules()
    assert "not-a-model" not in admins.rules()


def test_a_bad_model_ttl_is_refused_with_the_fix() -> None:
    bad_ttl: Any = "soon"

    class Bad(ModelAdmin):
        history_ttl = bad_ttl

    with pytest.raises(ModelAdminError, match="history_ttl") as found:
        ModelCatalog.build([Note], {Note: Bad})
    assert "Keep.FOREVER" in str(found.value)
    assert found.value.beanie_hint


def test_the_config_table_gives_the_ttl_of_a_collection() -> None:
    configured = AdminConfig(
        collections=read_collection_tables(
            {
                "Note": {"history_ttl": "P5D"},
                "Ledger": {"history_ttl": "forever"},
            }
        )
    )
    admins = AdminState(configured)
    admins.models = ModelCatalog.build([Ledger, Note], {})
    assert admins.rules()["Note"].ttl() == dt.timedelta(days=5)
    assert admins.rules()["Ledger"].ttl() is Keep.FOREVER
    assert "elsewhere" not in admins.rules()


def test_a_ttl_set_in_the_code_and_in_the_config_is_refused() -> None:
    class Short(ModelAdmin):
        history_ttl = dt.timedelta(days=3)

    admins = AdminState(
        AdminConfig(
            collections=read_collection_tables(
                {"Note": {"history_ttl": "P5D"}}
            )
        )
    )
    admins.models = ModelCatalog.build([Note], {Note: Short})
    with pytest.raises(AccessError, match="keep one") as found:
        admins.rules()
    assert found.value.beanie_hint
