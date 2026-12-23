"""Feature tests for optional-extra isolation in `beanie.executors.cli`:
core commands work without the admin extra, and commands whose optional extra
is missing exit with code 1 and a clean install message."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pymongo import MongoClient

from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    IMPORT_BLOCKER,
    REPOSITORY,
    environment_without_coverage,
)

pytestmark = pytest.mark.feature

ADMIN_BLOCKED = (
    "fastapi",
    "jinja2",
    "starlette",
    "uvicorn",
)


def _run_python(code: str) -> subprocess.CompletedProcess[str]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["beanie", "--help"],
        ["beanie", "migrations", "--help"],
        ["beanie", "auth", "--help"],
        ["beanie", "notebook", "--help"],
    ],
)
def test_core_cli_commands_work_without_the_admin_extra(
    argv: list[str],
) -> None:
    code = (
        "import sys\n"
        f"for name in {ADMIN_BLOCKED!r}:\n"
        "    sys.modules[name] = None\n"
        f"sys.argv = {argv!r}\n"
        "from beanie.executors.cli import cli\n"
        "cli()\n"
    )
    done = _run_python(code)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "command, blocked_package",
    [
        ("admin", "starlette"),
        ("admin", "uvicorn"),
        ("notebook-runner", "starlette"),
        ("notebook-runner", "httpx2"),
    ],
)
def test_a_part_of_a_missing_extra_is_a_clean_message_not_a_traceback(
    command: str,
    blocked_package: str,
    tmp_path: Path,
) -> None:
    if command == "admin":
        argv = ["beanie", "admin", "--connection-string", server_dsn()]
    else:
        token_file = tmp_path / "runner.token"
        token_file.write_text(
            "runner-secret-token-0123456789", encoding="utf-8"
        )
        token_file.chmod(0o600)
        argv = [
            "beanie",
            "notebook-runner",
            "--token-file",
            str(token_file),
            "--image",
            "notebook",
            "--check",
        ]
    code = (
        "import sys\n"
        f"sys.modules[{blocked_package!r}] = None\n"
        f"sys.argv = {argv!r}\n"
        "from beanie.executors.cli import cli\n"
        "cli()\n"
    )
    done = _run_python(code)
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr
    assert done.stderr.startswith("Error: "), done.stderr
    assert f"the package {blocked_package} is not installed" in done.stderr
    assert "pip install 'beanie[admin]'" in done.stderr


def test_root_group_turns_bare_module_not_found_into_clean_click_error() -> (
    None
):
    code = (
        "BLOCKED = {'beanie.executors._admin_server': "
        "ModuleNotFoundError(\"No module named 'starlette'\", name='starlette')}\n"
        + IMPORT_BLOCKER
        + "sys.argv = ['beanie', 'admin', '--help']\n"
        "from beanie.executors.cli import cli\n"
        "cli()\n"
    )
    done = _run_python(code)
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr
    assert done.stderr.startswith("Error: "), done.stderr
    assert "pip install 'beanie[admin]'" in done.stderr


def test_notebook_runner_help_works_without_admin_or_runner_extras() -> None:
    blocked = (*ADMIN_BLOCKED, "docker", "httpx")
    code = (
        "import sys\n"
        f"for name in {blocked!r}:\n"
        "    sys.modules[name] = None\n"
        "sys.argv = ['beanie', 'notebook-runner', '--help']\n"
        "from beanie.executors.cli import cli\n"
        "cli()\n"
    )
    done = _run_python(code)
    assert done.returncode == 0, done.stderr
    assert "--token-file" in done.stdout
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("door", ["admin", "mcp"])
def test_role_list_and_notebook_role_create_do_not_import_admin_or_web_extras(
    door: str,
) -> None:
    db_name = unique_database_name(f"cli_no_admin_{door}")
    dsn = server_dsn()
    client: MongoClient[Any] = MongoClient(dsn)
    try:
        cases: tuple[tuple[list[str], str, str | None, str | None], ...] = (
            (["role", "list"], "admin", None, None),
            (
                [
                    "role",
                    "create",
                    "analysts",
                    "--mode",
                    "read-only",
                    "--right",
                    "$tools:notebook-direct",
                    "--notebook-login",
                    "analysts",
                ],
                "Role analysts saved.",
                "analysts",
                "analysts",
            ),
            (
                [
                    "role",
                    "create",
                    "preset_analysts",
                    "--preset",
                    "analyst",
                    "--notebook-login",
                    "analysts_preset",
                ],
                "Role preset_analysts saved.",
                "preset_analysts",
                "analysts_preset",
            ),
        )
        for extra_args, expected_stdout, role_name, expected_login in cases:
            argv = [
                "beanie",
                door,
                "--connection-string",
                dsn,
                "--database",
                db_name,
                *extra_args,
            ]
            code = (
                "import sys\n"
                f"for name in {ADMIN_BLOCKED!r}:\n"
                "    sys.modules[name] = None\n"
                f"sys.argv = {argv!r}\n"
                "from beanie.executors.cli import cli\n"
                "try:\n"
                "    cli()\n"
                "except SystemExit as exc:\n"
                "    if exc.code not in (0, None):\n"
                "        raise\n"
                "assert 'beanie.platform.admin' not in sys.modules, (\n"
                "    'beanie.platform.admin was imported by ' + repr(sys.argv)\n"
                ")\n"
                f"for name in {ADMIN_BLOCKED!r}:\n"
                "    assert sys.modules.get(name) is None, (\n"
                "        f'{name} was imported by {sys.argv!r}'\n"
                "    )\n"
            )
            done = _run_python(code)
            assert done.returncode == 0, (
                f"argv={argv}\nstdout={done.stdout}\nstderr={done.stderr}"
            )
            assert expected_stdout in done.stdout
            assert "Traceback" not in done.stderr
            if role_name is not None:
                assert "Notebook with direct database access" in done.stdout
                assert (
                    "A person with this right can open a notebook that "
                    "connects to the database with the named MongoDB login "
                    "of this role."
                ) in done.stdout
                assert (
                    "Give this right only to people who may read every row "
                    "and field"
                ) in done.stdout
                doc = client[db_name]["_beanie_admin_roles"].find_one(
                    {"name": role_name}
                )
                assert doc is not None
                assert "$tools:notebook-direct" in doc["rights"]
                assert doc["notebook_login"] == expected_login
    finally:
        client.drop_database(db_name)
        client.close()
