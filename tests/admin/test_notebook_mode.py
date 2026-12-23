"""BEANI-2348 S5 (decision 1043 A): `NotebookMode` StrEnum replaces string/bool
notebook mode options; TOML accepts strings only (`"off"`, `"local"`,
`"container"`) and refuses `true`/`false` with a helpful hint.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any

import click
import pytest
from pydantic import ValidationError

from beanie.executors import _admin_server
from beanie.executors._config import read_config
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin import _notebook_setup as setup_mod
from beanie.platform.admin._notebook_setup import notebook_mode

pytestmark = pytest.mark.unit


def test_notebook_mode_enum_members() -> None:
    assert issubclass(NotebookMode, StrEnum)
    assert [(m.name, m.value) for m in NotebookMode] == [
        ("OFF", "off"),
        ("LOCAL", "local"),
        ("CONTAINER", "container"),
    ]


def test_legacy_notebook_modes_tuple_is_deleted() -> None:
    assert not hasattr(setup_mod, "NOTEBOOK_MODES")


def test_admin_config_notebook_accepts_enum_or_none() -> None:
    assert AdminConfig().notebook is None
    assert AdminConfig(notebook=NotebookMode.OFF).notebook is NotebookMode.OFF
    assert (
        AdminConfig(notebook=NotebookMode.LOCAL).notebook is NotebookMode.LOCAL
    )
    assert (
        AdminConfig(notebook=NotebookMode.CONTAINER).notebook
        is NotebookMode.CONTAINER
    )


@pytest.mark.parametrize(
    "bad", [True, False, "off", "local", "container", "cloud", 1]
)
def test_admin_config_notebook_refuses_booleans_and_raw_strings(
    bad: Any,
) -> None:
    with pytest.raises(ValidationError, match="notebook"):
        AdminConfig(notebook=bad)


@pytest.mark.parametrize(
    "configured, run, expected",
    [
        (None, RunMode.LOCAL, NotebookMode.LOCAL),
        (None, RunMode.SERVER, NotebookMode.OFF),
        (None, RunMode.EMBEDDED, NotebookMode.OFF),
        (NotebookMode.OFF, RunMode.LOCAL, NotebookMode.OFF),
        (NotebookMode.LOCAL, RunMode.LOCAL, NotebookMode.LOCAL),
        (NotebookMode.CONTAINER, RunMode.SERVER, NotebookMode.CONTAINER),
    ],
)
def test_notebook_mode_resolves_to_enum(
    configured: NotebookMode | None,
    run: RunMode,
    expected: NotebookMode,
) -> None:
    resolved = notebook_mode(AdminConfig(notebook=configured), run)
    assert resolved is expected


@pytest.mark.parametrize("raw", ["off", "local", "container"])
def test_toml_notebook_accepts_mode_strings(tmp_path: Path, raw: str) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text(f'[admin]\nnotebook = "{raw}"\n', encoding="utf-8")
    ctx = click.Context(click.Command("admin"))
    read_config(ctx, str(cfg), _admin_server.CONFIG_SPEC)
    settings = _admin_server.AdminSettings.from_context(ctx)
    expected = NotebookMode(raw)
    assert settings.notebook is expected
    assert AdminConfig(notebook=settings.notebook).notebook is expected


@pytest.mark.parametrize("raw_bool", ["true", "false"])
def test_toml_notebook_refuses_booleans_with_helpful_hint(
    tmp_path: Path, raw_bool: str
) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text(f"[admin]\nnotebook = {raw_bool}\n", encoding="utf-8")
    ctx = click.Context(click.Command("admin"))
    with pytest.raises(click.ClickException) as caught:
        read_config(ctx, str(cfg), _admin_server.CONFIG_SPEC)
    text = str(caught.value)
    assert "notebook" in text
    assert '"local"' in text
    assert '"off"' in text


def test_toml_notebook_refuses_unknown_string(tmp_path: Path) -> None:
    cfg = tmp_path / "beanie.toml"
    cfg.write_text('[admin]\nnotebook = "docker"\n', encoding="utf-8")
    ctx = click.Context(click.Command("admin"))
    with pytest.raises(click.ClickException) as caught:
        read_config(ctx, str(cfg), _admin_server.CONFIG_SPEC)
    text = str(caught.value)
    assert "off" in text
    assert "local" in text
    assert "container" in text
