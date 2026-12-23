"""Unit tests for the public `beanie.platform.admin.Executor` extension point and
`run_notebook_runner`."""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import click
import pytest

import beanie.platform.admin
from beanie.exceptions import AdminSettingsError
from beanie.platform.admin import (
    Channel,
    ContainerInfo,
    ContainerSpec,
    Executor,
    run_notebook_runner,
)

pytestmark = pytest.mark.unit

TOKEN = "t" * 40
OTHER = "p" * 40


class StubExecutor(Executor):
    """Minimal foreign executor implementing only the five public interface methods."""

    async def start(self, spec: ContainerSpec) -> str:
        return "stub-handle"

    async def stop(self, handle: str) -> None:
        return None

    async def status(self, handle: str) -> ContainerInfo:
        return ContainerInfo(handle=handle, running=True, exit_code=None)

    async def list_labeled(
        self, label: str, value: str
    ) -> Sequence[ContainerInfo]:
        return []

    async def attach(self, handle: str) -> Channel:
        raise NotImplementedError


@pytest.fixture
def secret_files(tmp_path: Path) -> tuple[str, str]:
    made: list[str] = []
    for name, text in (("token", TOKEN), ("panel", OTHER)):
        path = tmp_path / name
        path.write_text(text + "\n", encoding="utf-8")
        if sys.platform != "win32":
            path.chmod(0o600)
        made.append(str(path))
    return made[0], made[1]


def test_the_extension_point_is_public() -> None:
    for name in (
        "Executor",
        "Channel",
        "ContainerInfo",
        "ContainerSpec",
        "run_notebook_runner",
    ):
        assert name in beanie.platform.admin.__all__


def test_an_executor_without_the_five_calls_cannot_be_made() -> None:
    class IncompleteExecutor(Executor):
        async def start(self, spec: ContainerSpec) -> str:
            return "x"

    incomplete_cls: Any = IncompleteExecutor
    with pytest.raises(TypeError):
        incomplete_cls()


def test_the_value_must_be_an_executor() -> None:
    bad_executor: Any = object()
    with pytest.raises(AdminSettingsError) as caught:
        run_notebook_runner(bad_executor, [])
    assert "Executor" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "beanie.platform.admin.Executor" in caught.value.beanie_hint


def test_run_notebook_runner_docstring_documents_admin_settings_error() -> (
    None
):
    doc = run_notebook_runner.__doc__ or ""
    assert "AdminSettingsError" in doc
    assert "TypeError" not in doc


def test_check_with_a_foreign_executor_does_not_look_for_docker(
    secret_files: tuple[str, str], capsys: Any
) -> None:
    token, _panel = secret_files
    run_notebook_runner(
        StubExecutor(),
        [
            "--token-file",
            token,
            "--image",
            "ok/image",
            "--allow-tag",
            "--check",
        ],
    )
    assert "the executor is the one given by the program" in (
        capsys.readouterr().out
    )


def test_without_an_executor_check_uses_the_docker_engine(
    secret_files: tuple[str, str], tmp_path: Path, capsys: Any
) -> None:
    token, _panel = secret_files
    missing_socket = tmp_path / "missing-engine.sock"
    with pytest.raises(click.ClickException) as caught:
        run_notebook_runner(
            None,
            [
                "--token-file",
                token,
                "--image",
                "ok/image",
                "--allow-tag",
                "--engine-socket",
                str(missing_socket),
                "--check",
            ],
        )
    assert "problem(s) found" in caught.value.message
    captured = capsys.readouterr()
    assert "the executor is the one given by the program" not in captured.out
    assert "the executor is the one given by the program" not in captured.err
    assert (
        str(missing_socket) in captured.err or "engine" in captured.err.lower()
    )
