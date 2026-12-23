"""Refusal text contracts: rights-based refusal wording.

Policy refusals and MCP tool descriptions speak of rights rather than modes.
"""

from __future__ import annotations

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.access._validate import validate_pipeline
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import scratch_database

pytestmark = pytest.mark.contract


def _policy(*held: Right, mode: Mode = Mode.FULL) -> Policy:
    active = frozenset(held) if held else frozenset({Right.READ, Right.QUERY})
    return Policy(
        mode=mode,
        person=effective(
            [
                AccessRole(
                    name="scoped",
                    mode=mode,
                    collections=Collections.SELECTED,
                    select=(Name("orders"),),
                    rights=active,
                )
            ]
        ),
    )


@pytest.mark.parametrize(
    "missing, right",
    [
        (Right.EDIT, "Change"),
        (Right.CREATE, "Add"),
        (Right.DELETE, "Delete"),
    ],
)
def test_a_missing_right_is_named_by_its_name_not_by_a_mode(
    missing: Right, right: str
) -> None:
    with pytest.raises(PolicyError) as found:
        _policy().require("orders", missing)
    hint = found.value.beanie_hint or ""
    text = f"{found.value} {hint}"
    assert right in str(found.value)
    assert "orders" in str(found.value)
    assert "mode" not in text
    assert "View" in hint
    assert "Query" in hint


def test_a_collection_without_any_right_says_not_available() -> None:
    with pytest.raises(PolicyError) as found:
        _policy(Right.READ).require("payments", Right.QUERY)
    assert "payments" in str(found.value)
    assert "not available" in str(found.value)
    assert found.value.beanie_hint is not None
    assert "mode" not in f"{found.value} {found.value.beanie_hint}"


def test_a_pipeline_that_writes_is_refused_without_naming_a_mode() -> None:
    with pytest.raises(PolicyError) as found:
        validate_pipeline([{"$out": "y"}], _policy(mode=Mode.FULL))
    assert "not allowed in a read" in str(found.value)
    assert found.value.beanie_hint is not None
    assert "mode" not in f"{found.value} {found.value.beanie_hint}"


async def test_the_tool_texts_speak_of_rights_not_of_a_mode() -> None:
    async with scratch_database("acc_ref_tools") as db:
        box = Toolbox(DataService(db, Policy(mode=Mode.FULL), models={}))
        tools = box.tools()
        assert len(tools) > 0
        for tool in tools:
            assert " mode " not in tool.description, tool.name
