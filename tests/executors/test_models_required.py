"""`beanie admin` and `beanie mcp` need `--models`: without it they stop and
say how to make the models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")
pytest.importorskip("fastapi")


@pytest.mark.parametrize("product", ["admin", "mcp"])
def test_a_start_without_models_stops_and_names_both_generate_commands(
    product: str,
) -> None:
    result: Any = CliRunner().invoke(
        cli, [product, "--connection-string", server_dsn()]
    )
    assert result.exit_code != 0
    assert "--models" in result.output
    assert "beanie generate models" in result.output
    assert "beanie generate app" in result.output


@pytest.mark.parametrize("product", ["admin", "mcp"])
@pytest.mark.parametrize(
    "text, words",
    [
        ("schema_models = true\n", "schema_models is not a setting"),
        ("[sample]\nsize = 3\n", "[sample] is not a section"),
    ],
)
def test_the_settings_that_made_models_from_a_sample_are_gone(
    tmp_path: Path, product: str, text: str, words: str
) -> None:
    path = tmp_path / "beanie.toml"
    path.write_text(text, encoding="utf-8")
    result: Any = CliRunner().invoke(
        cli,
        [product, "--connection-string", server_dsn(), "--config", str(path)],
    )
    assert result.exit_code != 0
    assert words in result.output
