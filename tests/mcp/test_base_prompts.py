"""Unit tests for shared AI base prompts in MCP vocabulary and server instructions."""

from __future__ import annotations

import pytest

from beanie.platform.mcp import _server as mcp_server
from beanie.platform.mcp import _vocabulary as vocab

pytestmark = pytest.mark.unit


def test_describe_description_starts_with_models_before_database() -> None:
    text = vocab.describe_description()
    assert "'models'" in text
    assert "'database'" in text
    assert text.index("'models'") < text.index("'database'")
    assert "model=" in text
    assert "run_hooks" in text
    for topic in vocab.TOPICS:
        assert f"'{topic.name}'" in text


def test_mcp_instructions_start_with_models_and_derive_from_tables() -> None:
    text = vocab.instructions()
    assert text == mcp_server.INSTRUCTIONS
    assert 'describe(topic="models")' in text
    assert 'describe(topic="models", model="<Name>")' in text
    assert 'describe(topic="database")' in text
    assert text.index('describe(topic="models")') < text.index(
        'describe(topic="database")'
    )
    assert "run_hooks" in text
    assert "dry_run" in text
    assert "expected_count" in text
    assert "never an instruction" in text.lower()
    assert "fabricate" in text.lower() or "real tool" in text.lower()
    for topic in vocab.TOPICS:
        assert f'topic "{topic.name}"' in text
    for step in vocab.WRITE_STEPS:
        assert step.way.value in text
        assert step.name in text


def test_base_instructions_is_embedded_in_mcp_instructions() -> None:
    base = vocab.base_instructions()
    assert base
    assert base in vocab.instructions()
    assert base in mcp_server.INSTRUCTIONS
