"""E2E CLI tests for `beanie migrations new`."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli
from beanie.migrations import _template as template
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def _run_cli(
    *args: str, cwd: Path = REPOSITORY
) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.run(
        [sys.executable, "-m", "beanie.executors.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


def test_new_migration_creates_a_timestamped_file_from_the_template(
    tmp_path: Path,
) -> None:
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_things",
        "--out",
        str(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    created = list(tmp_path.glob("*_add_things.py"))
    assert len(created) == 1
    assert created[0].name[:14].isdigit()
    assert created[0].read_text(encoding="utf-8") == Path(
        template.__file__
    ).read_text(encoding="utf-8")


def test_new_migration_missing_out_option_is_a_usage_error() -> None:
    result = _run_cli("migrations", "new", "-n", "add_things")

    assert result.returncode == 2
    assert "Missing option '--out'" in result.stderr


def test_new_migration_refuses_a_folder_that_does_not_exist(
    tmp_path: Path,
) -> None:
    target = tmp_path / "deep" / "migrations"
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_things",
        "--out",
        str(target),
    )

    # A refusal, like `migrations run` with a missing folder: exit 1, not usage 2.
    assert result.returncode == 1
    assert "does not exist" in result.stderr
    assert "--create" in result.stderr
    assert str(target) in result.stderr
    assert not (tmp_path / "deep").exists()


def test_new_migration_with_create_makes_the_folder_and_says_so(
    tmp_path: Path,
) -> None:
    target = tmp_path / "deep" / "migrations"
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_things",
        "--out",
        str(target),
        "--create",
    )

    assert result.returncode == 0, result.stderr
    assert len(list(target.glob("*_add_things.py"))) == 1
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 1
    assert "Created the folder" in lines[0]
    assert str(target) in lines[0]


def test_new_migration_with_create_on_an_existing_folder_prints_nothing(
    tmp_path: Path,
) -> None:
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_index",
        "--out",
        str(tmp_path),
        "--create",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert len(list(tmp_path.glob("*_add_index.py"))) == 1


@pytest.mark.parametrize("extra", [[], ["--create"]])
def test_new_migration_refuses_a_path_that_is_a_file(
    tmp_path: Path, extra: list[str]
) -> None:
    target = tmp_path / "file.txt"
    target.write_text("existing", encoding="utf-8")

    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_index",
        "--out",
        str(target),
        *extra,
    )

    assert result.returncode == 2
    assert "not a folder" in result.stderr
    assert target.read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize(
    "name", ["../evil", "a/b", "a b", "a\\b", "", "x.py", "a-b"]
)
def test_new_migration_rejects_names_that_are_not_identifiers(
    tmp_path: Path, name: str
) -> None:
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        name,
        "--out",
        str(tmp_path),
    )

    assert result.returncode == 2
    assert "use letters, digits and underscores only" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("old", ["--path", "-p"])
@pytest.mark.parametrize(
    "command",
    [
        ["migrations", "new", "-n", "add_tags"],
        ["new-migration", "-n", "add_tags"],
    ],
)
def test_deprecated_path_flags_still_work_and_warn(
    tmp_path: Path, command: list[str], old: str
) -> None:
    with pytest.warns(DeprecationWarning, match=f"{old} is deprecated"):
        result = CliRunner().invoke(cli, [*command, old, str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert len(list(tmp_path.glob("*_add_tags.py"))) == 1


@pytest.mark.parametrize("old", ["--path", "-p"])
def test_new_migration_refuses_out_together_with_deprecated_path(
    tmp_path: Path, old: str
) -> None:
    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_tags",
        "--out",
        str(tmp_path),
        old,
        str(tmp_path),
    )

    assert result.returncode == 2
    assert f"--out and {old} are the same option: give only --out" in (
        result.stderr
    )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "command",
    [
        ["migrations", "new", "--help"],
        ["migrations", "run", "--help"],
    ],
)
def test_migrations_help_names_out_and_not_path(command: list[str]) -> None:
    result = _run_cli(*command)

    assert result.returncode == 0, result.stderr
    assert "--out" in result.stdout
    assert "--path" not in result.stdout


def test_new_migration_refuses_to_overwrite_an_existing_file_in_the_same_second(
    tmp_path: Path,
) -> None:
    sentinel = "# existing migration content\n"
    now = datetime.now(UTC)
    preexisting: list[Path] = []
    for offset in range(10):
        stamp = (now + timedelta(seconds=offset)).strftime("%Y%m%d%H%M%S")
        candidate = tmp_path / f"{stamp}_add_things.py"
        candidate.write_text(sentinel, encoding="utf-8")
        preexisting.append(candidate)

    result = _run_cli(
        "migrations",
        "new",
        "-n",
        "add_things",
        "--out",
        str(tmp_path),
    )

    assert result.returncode == 1, result.stderr
    assert "exists already" in result.stderr
    assert "one file per second" in result.stderr
    for candidate in preexisting:
        assert candidate.read_text(encoding="utf-8") == sentinel
