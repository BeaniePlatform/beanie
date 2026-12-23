"""docs/batteries/admin-models.md, "Hooks and the panel": the example that
turns `run_hooks` on is run, and the page says what each way does."""

from __future__ import annotations

import re
from typing import Any

import pytest

from beanie.platform.access._collection_rules import hooks_on
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._app import AdminState
from beanie.platform.admin._models import ModelCatalog
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "admin-models.md"


def _example() -> str:
    blocks = re.findall(r"```python\n(.*?)```", PAGE.read_text(), re.DOTALL)
    [found] = [block for block in blocks if "run_hooks = True" in block]
    return found


def test_the_example_turns_the_hooks_of_one_model_on() -> None:
    scope: dict[str, Any] = {}
    exec(compile(_example(), str(PAGE), "exec"), scope)
    state = AdminState(AdminConfig())
    state.models = ModelCatalog.build(
        [scope["Invoice"], scope["Note"]],
        {scope["Invoice"]: scope["InvoiceAdmin"]},
    )
    assert hooks_on(state.rules()) == frozenset({"invoices"})


@pytest.mark.parametrize(
    "words",
    [
        "`run_hooks`",
        "by query",
        "by object",
        "all or nothing",
        "skip_actions_on",
        "state management",
        "Restore",
        "by object, hooks skipped",
        "a delete or a restore goes by object only where the hooks must run",
    ],
)
def test_the_page_says_what_the_switch_does(words: str) -> None:
    assert words in PAGE.read_text()


def test_the_page_offers_no_read_only_field() -> None:
    text = PAGE.read_text()
    assert "readonly_fields" not in text
    assert "Hooks and the panel" in text
