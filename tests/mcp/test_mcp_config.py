"""Unit tests for `McpConfig` validation and `open_session` model wiring."""

from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import CollectionNotInitializedError
from beanie.platform.mcp import McpConfig, open_session
from tests.support.database import init, server_dsn

pytestmark = pytest.mark.unit

pytest.importorskip("mcp")


class Gadget(Document):
    name: str


class UnboundGadget(Document):
    name: str


def test_mcp_config_defaults() -> None:
    config = McpConfig()
    assert config.mode == "read-only"
    assert config.run == "local"
    assert config.local_role.name == "local"
    assert config.select_names == ()
    assert config.select_prefixes == ()
    assert config.exclude_names == ()
    assert config.exclude_prefixes == ()
    assert config.default_limit == 20
    assert config.max_limit == 200
    assert config.max_time_ms == 10_000
    assert config.max_scan_docs is None
    assert config.max_affected == 100
    assert config.allow_hard_delete is False
    assert config.service_collection == "_beanie_admin"
    assert config.history is None


def test_mcp_config_is_frozen_and_forbids_unknown_fields() -> None:
    config: Any = McpConfig()
    with pytest.raises(ValidationError, match="Instance is frozen"):
        config.max_limit = 50
    with pytest.raises(
        ValidationError, match="Extra inputs are not permitted"
    ):
        McpConfig.model_validate({"unknown_setting": 1})


@pytest.mark.parametrize("name", ["", "ab"])
def test_mcp_config_rejects_short_service_collection(name: str) -> None:
    with pytest.raises(ValidationError, match="at least 3 characters"):
        McpConfig(service_collection=name)


def test_mcp_config_accepts_three_character_service_collection() -> None:
    assert McpConfig(service_collection="abc").service_collection == "abc"


@pytest.mark.parametrize(
    "field_name",
    [
        "default_limit",
        "max_limit",
        "max_time_ms",
        "max_scan_docs",
        "max_affected",
    ],
)
@pytest.mark.parametrize("bad_value", [0, -1])
def test_mcp_config_rejects_non_positive_limits(
    field_name: str, bad_value: int
) -> None:
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        McpConfig.model_validate({field_name: bad_value})


async def test_open_session_exposes_initialized_models() -> None:
    async with (
        init(Gadget, skip_indexes=True, skip_search_indexes=True) as database,
        open_session(
            server_dsn(),
            database.name,
            McpConfig(),
            models=[Gadget],
        ) as session,
    ):
        assert session.models == {"Gadget": Gadget}
        assert session.local_toolbox().models == {"Gadget": Gadget}


async def test_open_session_refuses_uninitialized_model() -> None:
    async with init(
        Gadget, skip_indexes=True, skip_search_indexes=True
    ) as database:
        with pytest.raises(CollectionNotInitializedError) as exc_info:
            async with open_session(
                server_dsn(),
                database.name,
                McpConfig(),
                models=[UnboundGadget],
            ):
                pass
        assert "UnboundGadget" in str(exc_info.value)
        assert exc_info.value.beanie_hint
        assert "init_beanie" in exc_info.value.beanie_hint
