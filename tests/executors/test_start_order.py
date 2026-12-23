"""What `beanie mcp` and `beanie admin` check, and print, before and after
they start (audit S6d-005 and S6d-012).

A missing extra is named at once, before the database is asked (the same for
both commands); the one-time address of the admin panel, with its key, is
printed only when the panel is up, never for a start that fails.
"""

import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.database import server_dsn, unique_database_name
from tests.support.process import (
    REPOSITORY,
    environment_without_coverage,
    read_until,
    run_python,
    stop,
)
from tests.support.servers import FREE_PORT, LOCALHOST, closed_dsn

pytestmark = pytest.mark.feature

MODELS = (
    "from beanie import Document\n\n\nclass Pet(Document):\n    name: str\n"
)
CLI = (
    "import sys\n"
    "{blocked}"
    "sys.argv = {argv!r}\n"
    "from beanie.executors.cli import cli\n"
    "cli()\n"
)


def _child(
    folder: Path,
    argv: list[str],
    blocked: tuple[str, ...],
    first: Path | None = None,
) -> tuple[str, dict[str, str]]:
    """The code and the environment of a `beanie` command that runs in a
    child process in `folder` (which holds the models module and is also the
    home)."""
    (folder / "start_models.py").write_text(MODELS, encoding="utf-8")
    env = environment_without_coverage()
    env["HOME"] = str(folder)
    first_path = f"{first}:" if first is not None else ""
    env["PYTHONPATH"] = f"{first_path}{REPOSITORY}:{folder}"
    code = CLI.format(
        blocked="".join(f"sys.modules[{name!r}] = None\n" for name in blocked),
        argv=["beanie", *argv],
    )
    return code, env


def _beanie(
    folder: Path,
    argv: list[str],
    *,
    blocked: tuple[str, ...] = (),
    first: Path | None = None,
) -> tuple[int, str, str]:
    """Run the `beanie` command to its end and return the exit code, the
    standard output and the error output."""
    code, env = _child(folder, argv, blocked, first)
    done = run_python(code, cwd=folder, env=env, isolated=False)
    return done.returncode, done.stdout, done.stderr


def _admin(*options: str, dsn: str, port: int | None = None) -> list[str]:
    argv = ["admin", "--connection-string", dsn, *options]
    return argv if port is None else [*argv, "--port", str(port)]


def test_mcp_without_its_extra_names_the_extra_before_it_asks_the_database(
    tmp_path: Path,
) -> None:
    code, _, err = _beanie(
        tmp_path,
        [
            "mcp",
            "--models",
            "start_models",
            "--connection-string",
            closed_dsn(unique_database_name("start_order"), 3000),
            "--connect-timeout-ms",
            "3000",
        ],
        blocked=("mcp",),
    )
    assert code == 1, err
    assert "Traceback" not in err
    assert "the package mcp is not installed" in err
    assert "pip install 'beanie[mcp]'" in err
    assert "server selection" not in err


def test_mcp_with_a_broken_install_says_what_is_broken_before_it_asks_the_database(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "broken"
    (broken / "mcp").mkdir(parents=True)
    (broken / "mcp" / "__init__.py").write_text(
        "raise ImportError('mcp cannot be loaded here')\n", encoding="utf-8"
    )
    code, _, err = _beanie(
        tmp_path,
        [
            "mcp",
            "--models",
            "start_models",
            "--connection-string",
            closed_dsn(unique_database_name("start_order"), 3000),
            "--connect-timeout-ms",
            "3000",
        ],
        first=broken,
    )
    assert code == 1, err
    assert "mcp cannot be loaded here" in err
    assert "server selection" not in err


def test_admin_without_its_extra_names_the_extra_before_it_asks_the_database(
    tmp_path: Path,
) -> None:
    code, out, err = _beanie(
        tmp_path,
        [
            "admin",
            "--models",
            "start_models",
            "--connection-string",
            closed_dsn(unique_database_name("start_order"), 3000),
            "--connect-timeout-ms",
            "3000",
        ],
        blocked=("uvicorn",),
    )
    assert code == 1, err
    assert "the package uvicorn is not installed" in err
    assert "pip install 'beanie[admin]'" in err
    assert "server selection" not in err
    assert "key=" not in out + err


def test_admin_that_cannot_listen_prints_no_address_and_no_key(
    tmp_path: Path,
) -> None:
    taken = socket.socket()
    taken.bind((LOCALHOST, FREE_PORT))
    taken.listen()
    port = taken.getsockname()[1]
    try:
        code, out, err = _beanie(
            tmp_path,
            [
                "admin",
                "--models",
                "start_models",
                "--connection-string",
                server_dsn(),
                "--database",
                unique_database_name("start_order"),
                "--port",
                str(port),
            ],
        )
    finally:
        taken.close()
    assert code != 0, out + err
    assert "key=" not in out + err
    assert "Beanie admin:" not in out + err


def test_admin_that_cannot_reach_the_database_prints_no_address_and_no_key(
    tmp_path: Path,
) -> None:
    dsn = closed_dsn(unique_database_name("start_order"), 500)
    code, out, err = _beanie(
        tmp_path,
        [
            "admin",
            "--models",
            "start_models",
            "--connection-string",
            dsn,
            "--connect-timeout-ms",
            "500",
        ],
    )
    assert code != 0, out + err
    assert "key=" not in out + err
    assert "Beanie admin:" not in out + err


def test_admin_whose_models_do_not_import_prints_no_address_and_no_key(
    tmp_path: Path,
) -> None:
    code, out, err = _beanie(
        tmp_path,
        [
            "admin",
            "--models",
            "no_such_models",
            "--connection-string",
            server_dsn(),
            "--database",
            unique_database_name("start_order"),
        ],
    )
    assert code != 0, out + err
    assert "key=" not in out + err
    assert "Beanie admin:" not in out + err


def test_admin_prints_its_address_once_and_only_when_the_panel_is_up(
    tmp_path: Path,
) -> None:
    with socket.socket() as probe:
        probe.bind((LOCALHOST, FREE_PORT))
        port = probe.getsockname()[1]
    code, env = _child(
        tmp_path,
        _admin(
            "--models",
            "start_models",
            "--database",
            unique_database_name("start_order"),
            dsn=server_dsn(),
            port=port,
        ),
        (),
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        read = read_until(process, "address works only", 30.0)
        assert f"Beanie admin: http://{LOCALHOST}:{port}/?key=" in read
        # the address is on the screen: the panel already listens
        with socket.create_connection((LOCALHOST, port), timeout=5.0):
            pass
    finally:
        rest = stop(process)
    assert (read + rest).count("Beanie admin:") == 1
    assert (read + rest).count("key=") == 1
