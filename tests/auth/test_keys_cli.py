"""`beanie auth keys new`: generates a signing key PEM for the user to keep."""

import os
import subprocess
import sys

import pytest
from click.testing import CliRunner

from beanie.auth.keys import SigningKey
from beanie.executors.cli import cli
from tests.ci.optional_imports import ROOT
from tests.support.process import IMPORT_BLOCKER

pytestmark = pytest.mark.feature


def run(*args: str):
    return CliRunner().invoke(cli, ["auth", "keys", "new", *args])


def test_it_prints_a_pem_that_loads_as_es256() -> None:
    result = run("--kid", "2026-12")
    assert result.exit_code == 0, result.output
    key = SigningKey.from_pem(result.stdout, kid="2026-12")
    assert key.alg == "ES256"
    assert key.can_sign is True


@pytest.mark.parametrize("alg", ["ES256", "Ed25519", "RS256"])
def test_every_algorithm(alg: str) -> None:
    result = run("--alg", alg, "--kid", "k1")
    assert result.exit_code == 0, result.output
    assert SigningKey.from_pem(result.stdout, kid="k1").alg == alg


def test_stdout_is_only_the_pem_so_it_can_be_redirected() -> None:
    result = run("--kid", "k1")
    lines = result.stdout.strip().splitlines()
    assert lines[0].startswith("-----BEGIN")
    assert lines[-1].startswith("-----END")


def test_the_kid_is_said_on_stderr_not_stdout() -> None:
    result = CliRunner().invoke(
        cli, ["auth", "keys", "new", "--kid", "my-kid"]
    )
    assert "my-kid" in result.stderr
    assert "my-kid" not in result.stdout


def test_the_default_kid_is_a_date() -> None:
    result = run()
    assert result.exit_code == 0
    kid = result.stderr.split("kid: ")[1].split()[0]
    assert len(kid) == 7
    assert kid[4] == "-"


def test_an_unknown_algorithm_is_refused() -> None:
    for bad in ("HS256", "none", "EdDSA", "ES384"):
        assert run("--alg", bad).exit_code == 2


def test_a_bad_kid_is_refused() -> None:
    result = run("--kid", "has space")
    assert result.exit_code != 0
    assert "kid" in result.output


def test_out_writes_a_file_and_prints_no_key(tmp_path) -> None:
    target = tmp_path / "jwt.pem"
    result = run("--kid", "k1", "--out", str(target))
    assert result.exit_code == 0, result.output
    assert "BEGIN" not in result.stdout
    assert SigningKey.from_pem(target.read_text(), kid="k1").can_sign


@pytest.mark.skipif(os.name == "nt", reason="file modes are a POSIX thing")
def test_out_file_is_private(tmp_path) -> None:
    target = tmp_path / "jwt.pem"
    run("--kid", "k1", "--out", str(target))
    assert (target.stat().st_mode & 0o777) == 0o600


def test_out_never_overwrites_without_force(tmp_path) -> None:
    target = tmp_path / "jwt.pem"
    target.write_text("keep me")
    result = run("--kid", "k1", "--out", str(target))
    assert result.exit_code != 0
    assert target.read_text() == "keep me"
    forced = run("--kid", "k1", "--out", str(target), "--force")
    assert forced.exit_code == 0
    assert "BEGIN" in target.read_text()


@pytest.mark.skipif(os.name == "nt", reason="file modes are a POSIX thing")
def test_force_makes_the_file_private_even_when_it_was_not(tmp_path) -> None:
    target = tmp_path / "jwt.pem"
    target.write_text("old")
    target.chmod(0o644)
    result = run("--kid", "k1", "--out", str(target), "--force")
    assert result.exit_code == 0, result.output
    assert (target.stat().st_mode & 0o777) == 0o600
    assert "BEGIN" in target.read_text()


def test_force_leaves_no_temporary_file_beside_the_key(tmp_path) -> None:
    target = tmp_path / "jwt.pem"
    target.write_text("old")
    run("--kid", "k1", "--out", str(target), "--force")
    assert [path.name for path in tmp_path.iterdir()] == ["jwt.pem"]


def test_a_missing_folder_is_a_clean_message_not_a_traceback(tmp_path) -> None:
    target = tmp_path / "no-such-folder" / "jwt.pem"
    for extra in ([], ["--force"]):
        result = run("--kid", "k1", "--out", str(target), *extra)
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert "no-such-folder" in result.stderr
        assert "Traceback" not in result.output


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs a folder that refuses"
)
def test_a_folder_that_refuses_is_a_clean_message(tmp_path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        result = run("--kid", "k1", "--out", str(folder / "jwt.pem"))
    finally:
        folder.chmod(0o700)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "jwt.pem" in result.stderr


def test_help_lists_the_command() -> None:
    result = CliRunner().invoke(cli, ["--help"])
    assert "auth" in result.output


def test_beanie_help_imports_no_key_code() -> None:
    code = (
        "import sys\n"
        "from click.testing import CliRunner\n"
        "from beanie.executors.cli import cli\n"
        "result = CliRunner().invoke(cli, ['--help'])\n"
        "assert result.exit_code == 0, result.output\n"
        "result = CliRunner().invoke(cli, ['auth', 'keys', 'new', '--help'])\n"
        "assert result.exit_code == 0, result.output\n"
        "print(sorted(n for n in sys.modules if n.split('.')[0] == 'joserfc'"
        " or n == 'beanie.auth.keys'))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "[]"


def test_a_kid_that_is_too_long_is_refused_and_nothing_is_printed() -> None:
    result = run("--kid", "k" * 65)
    assert result.exit_code != 0
    assert "64" in result.output
    assert "BEGIN" not in result.output


def test_without_the_jwt_extra_the_command_names_it() -> None:
    code = (
        "import importlib.abc, sys\nBLOCKED = {'joserfc'}\n"
        + IMPORT_BLOCKER
        + """
from click.testing import CliRunner
from beanie.executors.cli import cli
result = CliRunner().invoke(cli, ["auth", "keys", "new"])
print(result.exit_code)
print(result.output)
"""
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    code_line, output = done.stdout.split("\n", 1)
    assert code_line != "0"
    assert "pip install 'beanie[auth-jwt]'" in output
    assert "BEGIN" not in output
