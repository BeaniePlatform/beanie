"""One `Limits` class for both doors: the MCP server and the Admin panel are
configured the same way, validate the same way and make the same `Policy`,
and only the default of `max_affected` differs by door (100 for an agent,
1000 for a person at the panel)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from beanie._modes import Mode
from beanie.exceptions import PolicySettingsError
from beanie.platform.admin import AdminConfig
from beanie.platform.mcp import McpConfig

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

DOORS: list[type[Any]] = [McpConfig, AdminConfig]
LIMITS = (
    "default_limit",
    "max_limit",
    "max_time_ms",
    "max_scan_docs",
    "max_affected",
)
SAME = {
    "mode": Mode.FULL,
    "select_names": ("orders",),
    "exclude_prefixes": ("tmp_",),
    "default_limit": 5,
    "max_limit": 50,
    "max_time_ms": 900,
    "max_scan_docs": 200_000,
    "max_affected": 9,
    "allow_hard_delete": True,
}


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name", LIMITS)
@pytest.mark.parametrize("bad", [0, -1])
def test_a_limit_below_one_is_refused_the_same_way_by_both(
    door: type[Any], name: str, bad: int
) -> None:
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        door.model_validate({name: bad})


@pytest.mark.parametrize("door", DOORS)
def test_the_limits_default_alike_except_the_cap_of_one_write(
    door: type[Any],
) -> None:
    config = door()
    assert config.default_limit == 20
    assert config.max_limit == 200
    assert config.max_time_ms == 10_000
    assert config.max_scan_docs is None
    assert config.allow_hard_delete is False


def test_an_agent_may_change_100_documents_and_a_person_1000() -> None:
    assert McpConfig().to_policy().max_affected == 100
    assert AdminConfig().to_policy().max_affected == 1000


@pytest.mark.parametrize("door", DOORS)
def test_the_cap_of_one_write_is_set_in_the_same_way(door: type[Any]) -> None:
    assert door(max_affected=7).to_policy().max_affected == 7


def test_the_same_settings_make_the_same_policy_on_both_doors() -> None:
    assert McpConfig(**SAME).to_policy() == AdminConfig(**SAME).to_policy()


@pytest.mark.parametrize("door", DOORS)
def test_a_policy_that_contradicts_itself_is_the_same_error_on_both(
    door: type[Any],
) -> None:
    config = door(default_limit=50, max_limit=10)
    with pytest.raises(PolicySettingsError, match="default_limit") as refused:
        config.to_policy()
    assert refused.value.beanie_hint


@pytest.mark.parametrize("door", DOORS)
def test_the_service_collection_is_denied_to_everyone(door: type[Any]) -> None:
    policy = door(service_collection="_my_service").to_policy()
    assert not policy.collection_allowed("_my_service")
    assert policy.collection_allowed("orders")
