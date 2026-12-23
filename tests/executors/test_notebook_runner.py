"""Feature tests for `beanie notebook-runner`: CLI options, token files,
config files, engine and image checks, address and socket validation, direct
notebook login handling, process hardening, and live serving."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import click
import pytest
from click.testing import CliRunner, Result

from beanie.exceptions import ContainerError
from beanie.executors._notebook_runner import (
    _read_tokens,
    _warn_foreign_containers,
    derived_id,
    refuse_remote,
)
from beanie.executors.cli import cli
from tests.executors.docker_engine_server import (
    EngineState,
    docker_engine_server,
)
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import (
    LOCALHOST,
    closed_dsn,
    closed_port,
    closed_url,
)

pytestmark = pytest.mark.feature

TOKEN = "t" * 40
PANEL_TOKEN = "p" * 40
LOGIN_SECRET = "topsecret"


def run_cli(*args: str) -> Result:
    return CliRunner().invoke(cli, ["notebook-runner", *args])


def _login_uri(
    base_dsn: str,
    *,
    secret: str = LOGIN_SECRET,
    extra_query: str = "",
) -> str:
    parts = urlsplit(base_dsn)
    netloc = f"nb:{secret}@{parts.netloc}"
    query = (
        f"{parts.query}&{extra_query}"
        if parts.query and extra_query
        else (extra_query or parts.query)
    )
    return urlunsplit((parts.scheme, netloc, parts.path or "/shop", query, ""))


@pytest.fixture
def token_file(tmp_path: Path) -> str:
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n", encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)
    return str(path)


@pytest.fixture
def panel_token_file(tmp_path: Path) -> str:
    path = tmp_path / "panel-token"
    path.write_text(PANEL_TOKEN + "\n", encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)
    return str(path)


# -- Command registration and required options ---------------------------------


def test_notebook_runner_is_registered_and_exposes_login_file_option() -> None:
    assert "notebook-runner" in cli.list_commands(click.Context(cli))
    result = run_cli("--help")
    assert result.exit_code == 0, result.output
    assert "--login-file" in result.output


def test_runner_requires_token_file_and_at_least_one_image(
    token_file: str, panel_token_file: str
) -> None:
    no_args = run_cli()
    assert no_args.exit_code != 0
    assert "--token-file" in no_args.output

    no_image = run_cli(
        "--token-file", token_file, "--panel-token-file", panel_token_file
    )
    assert no_image.exit_code != 0
    assert "--image" in no_image.output


def test_image_flag_accepts_named_and_bare_values_and_refuses_empty_name(
    token_file: str,
) -> None:
    state = EngineState(images={"reg/x@sha256:1": [], "reg/y": []})
    with docker_engine_server(state) as socket_url:
        good = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "a=reg/x@sha256:1",
            "--image",
            "reg/y",
            "--engine-socket",
            socket_url,
        )
    assert good.exit_code == 0, good.output
    assert "ok:" in good.output

    bad = run_cli("--check", "--token-file", token_file, "--image", "=x")
    assert bad.exit_code != 0
    assert "name=reference" in bad.output


# -- Token files ---------------------------------------------------------------


def test_missing_or_short_token_file_is_refused(tmp_path: Path) -> None:
    missing = run_cli(
        "--check",
        "--token-file",
        str(tmp_path / "nope"),
        "--image",
        "ok/image",
    )
    assert missing.exit_code != 0
    assert "cannot read the token file" in missing.output

    short = tmp_path / "short"
    short.write_text("abc", encoding="utf-8")
    if sys.platform != "win32":
        short.chmod(0o600)
    too_short = run_cli(
        "--check", "--token-file", str(short), "--image", "ok/image"
    )
    assert too_short.exit_code != 0
    assert "too short" in too_short.output


@pytest.mark.skipif(sys.platform == "win32", reason="file modes are POSIX")
def test_world_readable_token_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "open"
    path.write_text(TOKEN, encoding="utf-8")
    path.chmod(0o644)
    result = run_cli(
        "--check", "--token-file", str(path), "--image", "ok/image"
    )
    assert result.exit_code != 0
    assert "chmod 600" in result.output


def test_both_tokens_are_required_when_serving_and_must_differ(
    token_file: str, tmp_path: Path
) -> None:
    missing_panel = run_cli("--token-file", token_file, "--image", "ok/image")
    assert missing_panel.exit_code != 0
    assert "--panel-token-file" in missing_panel.output

    same = tmp_path / "same"
    same.write_text(TOKEN, encoding="utf-8")
    if sys.platform != "win32":
        same.chmod(0o600)
    duplicate = run_cli(
        "--token-file",
        token_file,
        "--panel-token-file",
        str(same),
        "--image",
        "ok/image",
    )
    assert duplicate.exit_code != 0
    assert "must differ" in duplicate.output


# -- --check against local Docker API server -----------------------------------


def test_check_succeeds_when_engine_answers_and_image_exists(
    token_file: str,
) -> None:
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert "ok:" in result.output


def test_check_reports_engine_error_without_missing_image_hint(
    token_file: str,
) -> None:
    state = EngineState(
        image_error_status=500, image_error_message="socket hang up"
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code != 0
    assert "socket hang up" in result.output
    assert "pull it first" not in result.output


def test_check_names_missing_image_and_unreachable_engine(
    token_file: str,
) -> None:
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        missing = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "missing/image",
            "--engine-socket",
            socket_url,
        )
    assert missing.exit_code != 0
    assert "is not on this machine" in missing.output
    assert "podman pull" in missing.output

    unreachable = run_cli(
        "--check",
        "--token-file",
        token_file,
        "--image",
        "ok/image",
        "--engine-socket",
        closed_url("http"),
    )
    assert unreachable.exit_code != 0
    assert "does not answer" in unreachable.output


# -- Config file ---------------------------------------------------------------


def test_config_file_supplies_runner_options(
    tmp_path: Path, token_file: str
) -> None:
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        config = tmp_path / "runner.toml"
        escaped_token = token_file.replace("\\", "/")
        config.write_text(
            f'token_file = "{escaped_token}"\n'
            'image = ["ok/image"]\n'
            f'engine_socket = "{socket_url}"\n',
            encoding="utf-8",
        )
        result = run_cli("--check", "--config", str(config))
    assert result.exit_code == 0, result.output
    assert "ok:" in result.output


def test_invalid_config_value_is_a_clean_error(tmp_path: Path) -> None:
    config = tmp_path / "runner.toml"
    config.write_text('runtime = "kata"\n', encoding="utf-8")
    result = run_cli("--config", str(config))
    assert result.exit_code != 0
    assert "runtime" in result.output
    assert "Traceback" not in result.output


# -- Listen address, panel URL, and socket directory validation ----------------


def test_remote_listen_address_and_http_panel_url_are_refused(
    token_file: str, panel_token_file: str
) -> None:
    both = (
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
    )
    remote_listen = run_cli(
        "--listen", f"remote.example:{closed_port()}", *both
    )
    assert remote_listen.exit_code != 0
    assert "clear text" in remote_listen.output

    wildcard_ipv6 = run_cli("--listen", f"[::]:{closed_port()}", *both)
    assert wildcard_ipv6.exit_code != 0
    assert "clear text" in wildcard_ipv6.output

    http_panel = run_cli(
        "--panel-url", f"http://panel.example:{closed_port()}", *both
    )
    assert http_panel.exit_code != 0
    assert "not https" in http_panel.output


@pytest.mark.parametrize(
    "bad_listen",
    [
        "localhost",
        f"{LOCALHOST}:x",
        f"{LOCALHOST}:",
        "[::1]",
        "::1",
        "h:70000",
        "h:0",
    ],
)
def test_invalid_listen_forms_fail_cleanly(
    token_file: str, panel_token_file: str, bad_listen: str
) -> None:
    result = run_cli(
        "--listen",
        bad_listen,
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
    )
    assert result.exit_code != 0
    assert "--listen" in result.output
    assert "host:port" in result.output
    assert "Traceback" not in result.output
    assert not isinstance(result.exception, ValueError)


@pytest.mark.skipif(sys.platform == "win32", reason="folder modes are POSIX")
def test_socket_in_shared_directory_is_refused(
    token_file: str, panel_token_file: str, tmp_path: Path
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    result = run_cli(
        "--socket",
        str(shared / "runner.sock"),
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
    )
    assert result.exit_code != 0
    assert "private folder" in result.output


# -- Direct notebook login (env and file) --------------------------------------


def test_login_env_requires_relay_directory_without_leaking_secret(
    token_file: str, panel_token_file: str, monkeypatch: Any
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", _login_uri(closed_dsn("shop")))
    result = run_cli(
        "--check",
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
    )
    assert result.exit_code != 0
    assert "--relay-directory" in result.output
    assert LOGIN_SECRET not in result.output
    assert "BEANIE_NOTEBOOK_URI" not in os.environ


def test_unreadable_login_connection_string_is_reported_without_secret(
    token_file: str,
    panel_token_file: str,
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "BEANIE_NOTEBOOK_URI",
        _login_uri(closed_dsn("shop"), extra_query="authMechanism=GSSAPI"),
    )
    folder = tmp_path / "relay"
    folder.mkdir(mode=0o700)
    result = run_cli(
        "--check",
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
        "--relay-directory",
        str(folder),
    )
    assert result.exit_code != 0
    assert "GSSAPI" in result.output
    assert LOGIN_SECRET not in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="file modes are POSIX")
def test_login_file_rejects_world_readable_empty_and_missing(
    token_file: str, tmp_path: Path
) -> None:
    open_file = tmp_path / "open-login"
    open_file.write_text(_login_uri(closed_dsn("shop")), encoding="utf-8")
    open_file.chmod(0o644)
    open_result = run_cli(
        "--check",
        "--token-file",
        token_file,
        "--image",
        "ok/image",
        "--login-file",
        str(open_file),
    )
    assert open_result.exit_code != 0
    assert "chmod 600" in open_result.output

    empty_file = tmp_path / "empty-login"
    empty_file.write_text("\n", encoding="utf-8")
    empty_file.chmod(0o600)
    for bad_path in (empty_file, tmp_path / "missing-login"):
        bad_result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--login-file",
            str(bad_path),
        )
        assert bad_result.exit_code != 0
        assert "login" in bad_result.output


def test_login_file_and_login_env_together_are_refused(
    token_file: str,
    panel_token_file: str,
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    uri = _login_uri(closed_dsn("shop"))
    login_path = tmp_path / "login"
    login_path.write_text(uri, encoding="utf-8")
    if sys.platform != "win32":
        login_path.chmod(0o600)
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", uri)
    result = run_cli(
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "reg/x@sha256:" + "a" * 64,
        "--login-file",
        str(login_path),
    )
    assert result.exit_code != 0
    assert "one of" in result.output


def test_check_refuses_login_without_credentials_with_hint_once(
    token_file: str, tmp_path: Path
) -> None:
    login_path = tmp_path / "login"
    login_path.write_text(server_dsn() + "\n", encoding="utf-8")
    if sys.platform != "win32":
        login_path.chmod(0o600)
    folder = tmp_path / "relay"
    folder.mkdir(mode=0o700)
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--login-file",
            str(login_path),
            "--relay-directory",
            str(folder),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code != 0
    assert "no login (no user name)" in result.output
    assert result.output.count("read role only") == 1


def test_check_verifies_login_against_real_mongodb_without_leaking_secret(
    token_file: str, tmp_path: Path
) -> None:
    login_path = tmp_path / "login"
    login_path.write_text(_login_uri(server_dsn()) + "\n", encoding="utf-8")
    if sys.platform != "win32":
        login_path.chmod(0o600)
    folder = tmp_path / "relay"
    folder.mkdir(mode=0o700)
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--login-file",
            str(login_path),
            "--relay-directory",
            str(folder),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code != 0
    assert "problem:" in result.output
    assert LOGIN_SECRET not in result.output


# -- Process hardening and real serving ----------------------------------------


@pytest.mark.skipif(sys.platform != "linux", reason="PR_SET_DUMPABLE is Linux")
def test_check_hardens_process_core_limit_and_dumpable_flag(
    token_file: str,
) -> None:
    state = EngineState(images={"ok/image": []})
    script = (
        "import ctypes, resource, sys\n"
        "from click.testing import CliRunner\n"
        "from beanie.executors.cli import cli\n"
        "res = CliRunner().invoke(cli, sys.argv[1:])\n"
        "assert res.exit_code == 0, res.output\n"
        "core = resource.getrlimit(resource.RLIMIT_CORE)\n"
        "dumpable = ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)\n"
        "print(f'{core[0]},{core[1]},{dumpable}')\n"
    )
    with docker_engine_server(state) as socket_url:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                "notebook-runner",
                "--check",
                "--token-file",
                token_file,
                "--image",
                "ok/image",
                "--engine-socket",
                socket_url,
            ],
            capture_output=True,
            text=True,
            cwd=REPOSITORY,
            env=environment_without_coverage(),
            timeout=30,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "0,0,0"


def _wait_for_tcp(host: str, port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError(f"server did not start listening on {host}:{port}")


def _wait_for_unix_socket(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(0.2)
                sock.connect(str(path))
                sock.close()
                return
            except OSError:
                pass
        time.sleep(0.05)
    raise AssertionError(f"server did not start listening on unix:{path}")


def test_serving_starts_real_http_and_unix_socket_listeners(
    token_file: str, panel_token_file: str, tmp_path: Path
) -> None:
    runner_script = (
        "import sys\n"
        "from beanie.platform.admin import ContainerInfo, Executor, run_notebook_runner\n"
        "class QuietExecutor(Executor):\n"
        "    async def start(self, spec): return 'h'\n"
        "    async def stop(self, handle): return None\n"
        "    async def status(self, handle):\n"
        "        return ContainerInfo(handle=handle, running=True, exit_code=None)\n"
        "    async def list_labeled(self, label, value): return []\n"
        "    async def attach(self, handle): raise NotImplementedError\n"
        "run_notebook_runner(QuietExecutor(), sys.argv[1:])\n"
    )
    port = closed_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            runner_script,
            "--listen",
            f"{LOCALHOST}:{port}",
            "--token-file",
            token_file,
            "--panel-token-file",
            panel_token_file,
            "--image",
            "ok/image",
            "--per-person",
            "1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
    )
    try:
        _wait_for_tcp(LOCALHOST, port)
    finally:
        proc.terminate()
        stdout, stderr = proc.communicate(timeout=10)
    assert f"http://{LOCALHOST}:{port}" in stdout, stderr

    if sys.platform != "win32":
        private = tmp_path / "private"
        private.mkdir(mode=0o700)
        sock_path = private / "runner.sock"
        unix_proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                runner_script,
                "--socket",
                str(sock_path),
                "--token-file",
                token_file,
                "--panel-token-file",
                panel_token_file,
                "--image",
                "ok/image",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=REPOSITORY,
            env=environment_without_coverage(),
        )
        try:
            _wait_for_unix_socket(sock_path)
        finally:
            unix_proc.terminate()
            u_stdout, u_stderr = unix_proc.communicate(timeout=10)
        assert f"unix:{sock_path}" in u_stdout, u_stderr


# -- Runner limit validation, panel URL schemes, derived_id, orphan warning ----


@pytest.mark.parametrize(
    "flag,bad_value",
    [
        ("--memory-mb", "0"),
        ("--memory-mb", "-1"),
        ("--work-mb", "0"),
        ("--pids", "0"),
        ("--per-person", "0"),
        ("--total", "0"),
        ("--total", "-3"),
        ("--cpus", "0"),
        ("--cpus", "-0.5"),
        ("--cpus", "nan"),
        ("--cpus", "inf"),
        ("--cpus", "abc"),
        ("--cell-seconds", "0"),
        ("--cell-seconds", "nan"),
        ("--idle-seconds", "0"),
        ("--age-seconds", "0"),
    ],
)
def test_invalid_runner_limit_options_fail_cleanly_without_traceback(
    token_file: str,
    panel_token_file: str,
    flag: str,
    bad_value: str,
) -> None:
    result = run_cli(
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
        flag,
        bad_value,
    )
    assert result.exit_code == 2, (flag, bad_value, result.output)
    assert not isinstance(result.exception, ContainerError), (
        flag,
        bad_value,
        result.exception,
    )
    assert "Traceback" not in result.output
    assert flag in result.output, (flag, bad_value, result.output)
    lowered = result.output.lower()
    assert (
        "not in the range" in lowered
        or "above zero" in lowered
        or "finite" in lowered
        or "positive" in lowered
        or "not a valid floating point" in lowered
    ), (flag, bad_value, result.output)


def test_total_zero_with_login_file_and_relay_directory_is_rejected_not_coerced(
    token_file: str,
    panel_token_file: str,
    tmp_path: Path,
) -> None:
    login_path = tmp_path / "login"
    login_path.write_text(_login_uri(closed_dsn("shop")), encoding="utf-8")
    if sys.platform != "win32":
        login_path.chmod(0o600)
    relay_dir = tmp_path / "relay"
    relay_dir.mkdir(mode=0o700)
    result = run_cli(
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
        "--login-file",
        str(login_path),
        "--relay-directory",
        str(relay_dir),
        "--total",
        "0",
    )
    assert result.exit_code == 2, result.output
    assert "--total" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "config_line,limit_name",
    [
        ("memory_mb = 0", "memory_mb"),
        ("total = -3", "total"),
        ("cpus = -1.0", "cpus"),
    ],
)
def test_invalid_runner_limits_from_config_file_fail_cleanly_with_hint(
    token_file: str,
    panel_token_file: str,
    tmp_path: Path,
    config_line: str,
    limit_name: str,
) -> None:
    config = tmp_path / "runner.toml"
    escaped_token = token_file.replace("\\", "/")
    escaped_panel = panel_token_file.replace("\\", "/")
    config.write_text(
        f'token_file = "{escaped_token}"\n'
        f'panel_token_file = "{escaped_panel}"\n'
        'image = ["ok/image"]\n'
        f"{config_line}\n",
        encoding="utf-8",
    )
    result = run_cli("--config", str(config))
    assert result.exit_code != 0, result.output
    assert not isinstance(result.exception, ContainerError), result.exception
    assert "Traceback" not in result.output
    lowered = result.output.lower()
    assert limit_name in lowered or limit_name.replace("_", "-") in lowered, (
        result.output
    )
    assert "above zero" in lowered or "not in the range" in lowered, (
        result.output
    )


@pytest.mark.parametrize(
    "bad_panel_url_template",
    [
        "ws://panel.example:{port}",
        f"ws://{LOCALHOST}:{{port}}",
        "wss://panel.example:{port}",
        "ftp://panel.example:{port}",
        "panel.example:{port}",
        "//panel.example:{port}",
    ],
)
def test_non_http_and_schemeless_panel_urls_are_refused(
    bad_panel_url_template: str,
) -> None:
    bad_panel_url = bad_panel_url_template.format(port=closed_port())
    with pytest.raises(click.ClickException) as caught:
        refuse_remote(None, bad_panel_url, None)
    assert "http://host:port" in caught.value.message, (
        bad_panel_url,
        caught.value.message,
    )


@pytest.mark.parametrize(
    "bad_panel_url_template",
    [
        "ws://panel.example:{port}",
        "ftp://panel.example:{port}",
        "panel.example:{port}",
        "//panel.example:{port}",
    ],
)
def test_invalid_panel_url_schemes_are_refused_even_with_allow_remote(
    token_file: str,
    panel_token_file: str,
    bad_panel_url_template: str,
) -> None:
    bad_panel_url = bad_panel_url_template.format(port=closed_port())
    with pytest.raises(click.ClickException) as caught:
        _read_tokens(
            token_file,
            panel_token_file,
            check_only=False,
            listen=None,
            socket_path=None,
            panel_url=bad_panel_url,
            allow_remote=True,
        )
    assert "http://host:port" in caught.value.message, (
        bad_panel_url,
        caught.value.message,
    )


@pytest.mark.parametrize(
    "good_panel_url_template",
    [
        "https://panel.example:{port}",
        f"http://{LOCALHOST}:{{port}}",
        "unix:/tmp/beanie-panel.sock",
    ],
)
def test_allowed_panel_url_schemes_pass_without_allow_remote(
    token_file: str,
    panel_token_file: str,
    good_panel_url_template: str,
) -> None:
    good_panel_url = good_panel_url_template.format(port=closed_port())
    token, panel_token = _read_tokens(
        token_file,
        panel_token_file,
        check_only=False,
        listen=None,
        socket_path=None,
        panel_url=good_panel_url,
        allow_remote=False,
    )
    assert token == TOKEN
    assert panel_token == PANEL_TOKEN


def test_derived_id_uses_purpose_scoped_hmac_not_raw_sha256() -> None:
    from beanie.notebook._container.keys import derive

    assert derived_id(TOKEN) == "r-" + derive(TOKEN, "runner")[:12]
    assert (
        derived_id(TOKEN)
        != "r-" + hashlib.sha256(TOKEN.encode()).hexdigest()[:12]
    )


def test_startup_warns_about_containers_belonging_to_another_runner_id(
    token_file: str,
    panel_token_file: str,
) -> None:
    runner_script = (
        "import sys\n"
        "from beanie.platform.admin import ContainerInfo, Executor, run_notebook_runner\n"
        "class OrphanExecutor(Executor):\n"
        "    async def start(self, spec): return 'h'\n"
        "    async def stop(self, handle): return None\n"
        "    async def status(self, handle):\n"
        "        return ContainerInfo(id=handle, state='running')\n"
        "    async def list_labeled(self, label, value):\n"
        "        if (label, value) != ('beanie.notebook', '1'):\n"
        "            return []\n"
        "        return [ContainerInfo(id='old-c1', labels={'beanie.notebook': '1', 'beanie.runner': 'r-oldrotated12'})]\n"
        "    async def attach(self, handle): raise NotImplementedError\n"
        "run_notebook_runner(OrphanExecutor(), sys.argv[1:])\n"
    )
    port = closed_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            runner_script,
            "--listen",
            f"{LOCALHOST}:{port}",
            "--token-file",
            token_file,
            "--panel-token-file",
            panel_token_file,
            "--image",
            "ok/image",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
    )
    try:
        _wait_for_tcp(LOCALHOST, port)
    finally:
        proc.terminate()
        stdout, stderr = proc.communicate(timeout=10)
    assert "r-oldrotated12" in stderr, (stdout, stderr)
    assert "--runner-id" in stderr, (stdout, stderr)


def test_startup_does_not_warn_when_containers_match_own_runner_id(
    token_file: str,
    panel_token_file: str,
) -> None:
    runner_script = (
        "import sys\n"
        "from beanie.platform.admin import ContainerInfo, Executor, run_notebook_runner\n"
        "class OwnExecutor(Executor):\n"
        "    async def start(self, spec): return 'h'\n"
        "    async def stop(self, handle): return None\n"
        "    async def status(self, handle):\n"
        "        return ContainerInfo(id=handle, state='running')\n"
        "    async def list_labeled(self, label, value):\n"
        "        if (label, value) != ('beanie.notebook', '1'):\n"
        "            return []\n"
        "        return [ContainerInfo(id='own-c1', labels={'beanie.notebook': '1', 'beanie.runner': 'my-runner'})]\n"
        "    async def attach(self, handle): raise NotImplementedError\n"
        "run_notebook_runner(OwnExecutor(), sys.argv[1:])\n"
    )
    port = closed_port()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            runner_script,
            "--listen",
            f"{LOCALHOST}:{port}",
            "--token-file",
            token_file,
            "--panel-token-file",
            panel_token_file,
            "--runner-id",
            "my-runner",
            "--image",
            "ok/image",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
    )
    try:
        _wait_for_tcp(LOCALHOST, port)
    finally:
        proc.terminate()
        stdout, stderr = proc.communicate(timeout=10)
    assert "--runner-id" not in stderr, (stdout, stderr)
    assert "my-runner" not in stderr, (stdout, stderr)


def test_valid_positive_float_limit_is_accepted_by_cli(
    token_file: str,
) -> None:
    state = EngineState(images={"ok/image": []})
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "--check",
            "--token-file",
            token_file,
            "--image",
            "ok/image",
            "--cpus",
            "1.5",
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert "ok:" in result.output


def test_runner_container_error_during_setup_becomes_clean_click_error(
    token_file: str,
    panel_token_file: str,
) -> None:
    result = run_cli(
        "--token-file",
        token_file,
        "--panel-token-file",
        panel_token_file,
        "--image",
        "ok/image",
        "--memory-mb",
        "1" + "0" * 400,
    )
    assert result.exit_code == 1, result.output
    assert not isinstance(result.exception, ContainerError), result.exception
    assert "Traceback" not in result.output
    assert "memory_mb" in result.output, result.output
    assert "above zero" in result.output, result.output


def test_warn_foreign_containers_logs_warning_when_engine_listing_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class FailingExecutor:
        async def list_labeled(self, label: str, value: str) -> list[Any]:
            raise RuntimeError("engine unreachable")

    with caplog.at_level(logging.WARNING):
        asyncio.run(
            _warn_foreign_containers(
                FailingExecutor(), "my-runner", ("beanie.notebook", "1")
            )
        )
    assert "could not check for orphan notebook containers" in caplog.text
    assert "engine unreachable" in caplog.text
