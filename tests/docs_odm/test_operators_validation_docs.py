"""docs/odm/operators.md documents the operand validation boundary (BEANI-2362,
1074 A): a dedicated `## Operand validation` section states both halves of the
boundary — Python types and shapes are validated up front with `QueryError` and
a hint, while MongoDB-version-dependent values (BSON type names/numbers for
`Type` and regex flag letters for `RegEx`) pass through to the server without
hardcoded allow-lists."""

import re

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

PAGE = REPOSITORY / "docs" / "odm" / "operators.md"


def _section(text: str, heading: str) -> str:
    pattern = rf"(?ms)^## {re.escape(heading)}\n(.*?)(?=^## |\Z)"
    match = re.search(pattern, text)
    assert match is not None, f"Missing '## {heading}' section in {PAGE.name}"
    return match.group(1)


def test_operators_page_documents_operand_validation_boundary() -> None:
    text = PAGE.read_text(encoding="utf-8")
    body = _section(text, "Operand validation")
    lower = body.lower()

    # First half: up-front Python type/shape validation raising QueryError + hint
    assert "QueryError" in body
    assert "hint" in lower
    assert "python" in lower or "type" in lower
    assert "shape" in lower

    # Second half: DB-version-dependent values pass through without hardcoded lists
    assert "BSON" in body
    assert "`Type`" in body
    assert "`RegEx`" in body
    assert "flag" in lower
    assert "mongodb" in lower
    assert "hardcod" in lower or "allow-list" in lower or "future" in lower
