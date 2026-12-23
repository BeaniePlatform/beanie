"""Shared `[collections.NAME]` config table reader (`read_collection_tables` and
`CollectionRules`)."""

from __future__ import annotations

import datetime as dt
from types import MappingProxyType
from typing import Any

import pytest
from pydantic import ValidationError

from beanie.exceptions import AccessError
from beanie.platform.access import Keep
from beanie.platform.access._collection_rules import (
    CollectionRules,
    read_collection_tables,
)

pytestmark = pytest.mark.unit


def test_table_is_read_into_frozen_record_and_proxy() -> None:
    rules = read_collection_tables({"orders": {"history_ttl": "P12W"}})
    assert isinstance(rules, MappingProxyType)
    assert rules["orders"].ttl() == dt.timedelta(days=84)

    mutable_rule: Any = rules["orders"]
    with pytest.raises(ValidationError):
        mutable_rule.history_ttl = dt.timedelta(days=1)

    mutable_map: Any = rules
    with pytest.raises(TypeError):
        mutable_map["extra"] = CollectionRules()


def test_forever_and_omitted_ttl_is_none() -> None:
    rules = read_collection_tables(
        {"orders": {"history_ttl": "forever"}, "notes": {}}
    )
    assert rules["orders"].ttl() is Keep.FOREVER
    assert rules["notes"].ttl() is None


@pytest.mark.parametrize("key", ["types", "id_type"])
def test_the_model_decides_types_so_the_table_has_no_such_key(
    key: str,
) -> None:
    with pytest.raises(AccessError) as caught:
        read_collection_tables({"tags": {key: "string"}})
    assert f"{key} is not a setting" in caught.value.message
    assert (
        caught.value.beanie_hint == "The settings are history_ttl, run_hooks."
    )


@pytest.mark.parametrize(
    "tables, words",
    [
        ("orders", "must be tables"),
        ({"orders": "invalid"}, "must be a table"),
        ({"orders": {"soft_delete": "deleted_at"}}, "use_soft_delete"),
        ({"orders": {"colour": 1}}, "The settings are history_ttl"),
        ({"orders": {"history_ttl": 7}}, "must be text"),
        ({"orders": {"history_ttl": "soon"}}, "P365D"),
    ],
)
def test_invalid_collection_table_is_refused_with_fix(
    tables: Any, words: str
) -> None:
    with pytest.raises(AccessError, match="collections") as found:
        read_collection_tables(tables)
    assert words in str(found.value)


@pytest.mark.parametrize(
    "tables, words",
    [
        ({"": {}}, "collection name"),
        ({"$cmd": {}}, "collection name"),
        ({"a\x00b": {}}, "collection name"),
    ],
)
def test_a_bad_collection_name_stops_startup_with_fix(
    tables: Any, words: str
) -> None:
    with pytest.raises(AccessError) as found:
        read_collection_tables(tables)
    assert words in str(found.value)
    assert found.value.beanie_hint
