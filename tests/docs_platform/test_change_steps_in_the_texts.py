"""The hand-written lists of what `change` does name every step of the table
of steps, so a step added to the table is not missing from them."""

from __future__ import annotations

import beanie.platform.mcp._toolbox as toolbox
from beanie.platform.mcp._vocabulary import WRITE_STEPS
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "batteries" / "admin-assistant.md").read_text(
    "utf-8"
)


def test_the_assistant_page_names_every_step() -> None:
    line = next(
        row for row in PAGE.splitlines() if row.startswith("- **Change:**")
    )
    for step in WRITE_STEPS:
        assert step.name in line


def test_the_toolbox_docstring_names_every_step() -> None:
    assert toolbox.__doc__ is not None
    text = toolbox.__doc__.split("- `change`:")[1].split("- `generate`")[0]
    for step in WRITE_STEPS:
        assert step.name in text
