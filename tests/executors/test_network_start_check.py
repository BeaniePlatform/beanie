"""Unit tests for the shared network/TLS start-check helper and unified `proxy_headers` default."""

from __future__ import annotations

import socket
from pathlib import Path

import click
import pytest

from beanie.executors._common import (
    DEFAULT_PROXY_HEADERS,
    LOOPBACK_PROXY,
    check_network_start,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.unit


def test_default_proxy_headers_is_false() -> None:
    assert DEFAULT_PROXY_HEADERS is False


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_host_passes_without_tls_or_proxy_headers(host: str) -> None:
    trusted = check_network_start(
        host,
        insecure_message="plain HTTP is refused",
    )
    assert trusted is None


def test_non_loopback_plain_http_is_refused_with_caller_message() -> None:
    with pytest.raises(click.ClickException) as raised:
        check_network_start(
            "0.0.0.0",
            insecure_message="plain HTTP on 0.0.0.0 is refused",
        )
    assert raised.value.message == "plain HTTP on 0.0.0.0 is refused"


def test_non_loopback_with_tls_pair_passes() -> None:
    trusted = check_network_start(
        "0.0.0.0",
        tls_cert="/etc/ssl/cert.pem",
        tls_key="/etc/ssl/key.pem",
        insecure_message="plain HTTP is refused",
    )
    assert trusted is None


@pytest.mark.parametrize(
    "tls_cert, tls_key",
    [("/etc/ssl/cert.pem", None), (None, "/etc/ssl/key.pem")],
)
@pytest.mark.parametrize("allow_insecure", [False, True])
def test_half_tls_pair_is_refused(
    tls_cert: str | None, tls_key: str | None, allow_insecure: bool
) -> None:
    with pytest.raises(click.ClickException) as raised:
        check_network_start(
            "127.0.0.1",
            tls_cert=tls_cert,
            tls_key=tls_key,
            allow_insecure=allow_insecure,
            insecure_message="plain HTTP is refused",
        )
    assert "cert and key go together" in raised.value.message


def test_non_loopback_with_proxy_headers_passes_and_defaults_trusted_to_loopback() -> (
    None
):
    trusted = check_network_start(
        "0.0.0.0",
        proxy_headers=True,
        insecure_message="plain HTTP is refused",
    )
    assert trusted == LOOPBACK_PROXY


def test_proxy_headers_with_explicit_forwarded_allow_ips_returns_it() -> None:
    trusted = check_network_start(
        "0.0.0.0",
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5,10.0.0.6",
        insecure_message="plain HTTP is refused",
    )
    assert trusted == "10.0.0.5,10.0.0.6"


@pytest.mark.parametrize("allow_insecure", [False, True])
def test_forwarded_allow_ips_without_proxy_headers_is_refused(
    allow_insecure: bool,
) -> None:
    with pytest.raises(click.ClickException) as raised:
        check_network_start(
            "127.0.0.1",
            proxy_headers=False,
            forwarded_allow_ips="10.0.0.5",
            allow_insecure=allow_insecure,
            insecure_message="plain HTTP is refused",
        )
    assert "forwarded_allow_ips" in raised.value.message
    assert "--proxy-headers" in raised.value.message


@pytest.mark.parametrize("forwarded", ["*", "10.0.0.1,*"])
def test_wildcard_forwarded_allow_ips_warns_to_stderr_with_hint(
    capsys: pytest.CaptureFixture[str], forwarded: str
) -> None:
    trusted = check_network_start(
        "0.0.0.0",
        proxy_headers=True,
        forwarded_allow_ips=forwarded,
        insecure_message="plain HTTP is refused",
    )
    assert trusted == forwarded
    captured = capsys.readouterr()
    assert "X-Forwarded-*" in captured.err
    assert "list the addresses of your proxy instead" in captured.err


def test_explicit_allow_insecure_permits_non_loopback_plain_http() -> None:
    trusted = check_network_start(
        "0.0.0.0",
        allow_insecure=True,
        insecure_message="plain HTTP is refused",
    )
    assert trusted is None


def test_notebook_runner_uvicorn_config_uses_default_proxy_headers_false() -> (
    None
):
    pytest.importorskip("uvicorn")
    from beanie.executors._notebook_runner import _serve_config

    port = closed_port()
    cfg = _serve_config(
        lambda scope, receive, send: None, None, f"{LOCALHOST}:{port}"
    )
    assert cfg.proxy_headers is False
    assert cfg.host == LOCALHOST
    assert cfg.port == port

    uds_cfg = _serve_config(
        lambda scope, receive, send: None, "/tmp/beanie-runner.sock", None
    )
    assert uds_cfg.proxy_headers is False
    assert uds_cfg.uds == "/tmp/beanie-runner.sock"


def test_notebook_runner_serve_exercises_tcp_and_unix_socket_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("uvicorn")
    from beanie.executors._notebook_runner import _serve

    def noop_app(scope: object, receive: object, send: object) -> None:
        return None

    # 1. TCP branch: occupied loopback port fails fast via SystemExit after printing banner.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOCALHOST, 0))
    sock.listen(1)
    try:
        port = sock.getsockname()[1]
        with pytest.raises(SystemExit):
            _serve(noop_app, None, f"{LOCALHOST}:{port}")
    finally:
        sock.close()
    assert (
        f"notebook runner on http://{LOCALHOST}:{port}"
        in capsys.readouterr().out
    )

    # 2. Unix-socket branch: missing parent directory fails fast after printing banner.
    bad_sock = str(tmp_path / "missing_dir" / "runner.sock")
    with pytest.raises((SystemExit, OSError)):
        _serve(noop_app, bad_sock, None)
    assert f"notebook runner on unix:{bad_sock}" in capsys.readouterr().out


def test_mcp_http_config_defaults_proxy_headers_to_false() -> None:
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    from beanie.platform.mcp._runtime import _http_config

    port = closed_port()
    cfg = _http_config(lambda scope, receive, send: None, LOCALHOST, port)
    assert cfg.proxy_headers is False

    proxied = _http_config(
        lambda scope, receive, send: None,
        LOCALHOST,
        port,
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5",
    )
    assert proxied.proxy_headers is True
    assert proxied.forwarded_allow_ips == "10.0.0.5"


def test_admin_settings_default_proxy_headers_is_false() -> None:
    from beanie.executors._admin_server import AdminSettings, admin_command

    ctx = admin_command.make_context("admin", [])
    settings = AdminSettings.from_context(ctx)
    assert settings.proxy_headers is False
