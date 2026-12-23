"""Characterization tests pinning existing `beanie admin` and `beanie notebook-runner`
network start-check behavior before refactoring them onto `check_network_start`."""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.servers import closed_port

pytestmark = pytest.mark.scenario


def _write_plain_models(folder: Path, prefix: str) -> str:
    mod_name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    (folder / f"{mod_name}.py").write_text(
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    code: str\n"
        "    class Settings:\n"
        '        name = "orders"\n',
        encoding="utf-8",
    )
    return mod_name


def _write_token_file(folder: Path, name: str, value: str) -> Path:
    path = folder / name
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def test_admin_shared_network_start_checks(
    sync_database: Database[Any], tmp_path: Path
) -> None:
    pytest.importorskip("fastapi")
    mod_name = _write_plain_models(tmp_path, "adm_net")
    base = [
        "admin",
        "--connection-string",
        server_dsn(),
        "--database",
        sync_database.name,
        "--models",
        mod_name,
        "--run",
        "server",
    ]
    env = {"BEANIE_SECRET": "s" * 48}
    with contextlib.chdir(tmp_path):
        # 1. Non-loopback plain HTTP refused without TLS / proxy_headers / insecure_cookies
        plain = CliRunner(env=env).invoke(cli, [*base, "--host", "0.0.0.0"])
        assert plain.exit_code == 1
        assert "proxy_headers" in plain.output
        assert "insecure_cookies" in plain.output
        assert "beanie admin user create" not in plain.output

        # 2. Half TLS pair refused
        half_tls = CliRunner(env=env).invoke(
            cli, [*base, "--host", "127.0.0.1", "--tls-cert", "/tmp/cert.pem"]
        )
        assert half_tls.exit_code == 1
        assert "cert and key go together" in half_tls.output

        # 3. --forwarded-allow-ips without --proxy-headers refused
        no_proxy = CliRunner(env=env).invoke(
            cli,
            [
                *base,
                "--host",
                "127.0.0.1",
                "--forwarded-allow-ips",
                "10.0.0.5",
            ],
        )
        assert no_proxy.exit_code == 1
        assert "forwarded_allow_ips" in no_proxy.output
        assert "--proxy-headers" in no_proxy.output

        # 4. --insecure-cookies explicit override passes network check and reaches 0-users check
        insecure = CliRunner(env=env).invoke(
            cli, [*base, "--host", "0.0.0.0", "--insecure-cookies"]
        )
        assert insecure.exit_code == 1
        assert "beanie admin user create" in insecure.output

        # 5. Wildcard forwarded_allow_ips warns with hint and reaches 0-users check
        wildcard = CliRunner(env=env).invoke(
            cli,
            [
                *base,
                "--host",
                "0.0.0.0",
                "--proxy-headers",
                "--forwarded-allow-ips",
                "10.0.0.1,*",
            ],
        )
        assert wildcard.exit_code == 1
        assert "X-Forwarded-*" in wildcard.output
        assert "list the addresses of your proxy instead" in wildcard.output
        assert "beanie admin user create" in wildcard.output


def test_notebook_runner_enforces_shared_network_start_check(
    tmp_path: Path,
) -> None:
    tok1 = _write_token_file(tmp_path, "tok1", "a" * 32)
    tok2 = _write_token_file(tmp_path, "tok2", "b" * 32)
    any_host = "0.0.0.0"
    listen = f"{any_host}:{closed_port()}"
    refused = CliRunner().invoke(
        cli,
        [
            "notebook-runner",
            "--token-file",
            str(tok1),
            "--panel-token-file",
            str(tok2),
            "--listen",
            listen,
        ],
    )
    assert refused.exit_code == 1
    assert "--allow-remote" in refused.output
    assert "127.0.0.1" in refused.output
    assert "Traceback" not in refused.output

    allowed = CliRunner().invoke(
        cli,
        [
            "notebook-runner",
            "--token-file",
            str(tok1),
            "--panel-token-file",
            str(tok2),
            "--listen",
            listen,
            "--allow-remote",
        ],
    )
    assert allowed.exit_code == 1
    assert "--image" in allowed.output
    assert "Traceback" not in allowed.output
