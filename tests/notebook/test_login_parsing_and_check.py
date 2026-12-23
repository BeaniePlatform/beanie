"""Feature tests for notebook login URI parsing, TLS file error wrapping,
option whitelist, check_login diagnostics, and URI-aware scrubbing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
import pytest
from pymongo.errors import (
    ConfigurationError,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)

from beanie.exceptions import ContainerError
from beanie.executors._notebook_runner import _report_check
from beanie.notebook._container.login import check_login, parse_login

pytestmark = pytest.mark.feature

SCHEME = "mongo" + "db"


# -- Missing TLS files (OSError / FileNotFoundError) --------------------------


@pytest.mark.parametrize(
    "option_name",
    ["tlsCAFile", "tlsCertificateKeyFile", "tlsCRLFile"],
)
def test_parse_login_wraps_missing_tls_file_in_container_error(
    tmp_path: Path,
    option_name: str,
) -> None:
    """parse_login wraps missing TLS file paths in ContainerError(login) with a clear message and hint."""
    missing = tmp_path / "does-not-exist.pem"
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?tls=true&{option_name}={missing}"

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert "tls file" in str(error).lower()
    assert "cannot be read" in str(error).lower()
    assert error.beanie_hint is not None
    assert "path" in error.beanie_hint.lower()
    assert "permission" in error.beanie_hint.lower()
    assert "secret" not in str(error)
    assert "secret" not in error.beanie_hint


@pytest.mark.parametrize(
    "option_name",
    ["tlsCAFile", "tlsCertificateKeyFile", "tlsCRLFile"],
)
async def test_check_login_wraps_missing_tls_file_in_container_error(
    tmp_path: Path,
    option_name: str,
) -> None:
    """check_login wraps missing TLS file paths in ContainerError(login) with a clear message and hint."""
    missing = tmp_path / "does-not-exist.pem"
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?tls=true&{option_name}={missing}"

    with pytest.raises(ContainerError) as exc_info:
        await check_login(uri)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert "tls file" in str(error).lower()
    assert "cannot be read" in str(error).lower()
    assert error.beanie_hint is not None
    assert "path" in error.beanie_hint.lower()
    assert "permission" in error.beanie_hint.lower()
    assert "secret" not in str(error)
    assert "secret" not in error.beanie_hint


def test_cli_report_check_handles_missing_tls_file_without_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI --check reports missing TLS file cleanly via ClickException without leaking credentials."""
    missing = tmp_path / "does-not-exist.pem"
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?tls=true&tlsCAFile={missing}"

    with pytest.raises(click.ClickException) as exc_info:
        _report_check(None, {}, own=object(), login_texts=[uri])

    stderr = capsys.readouterr().err
    assert "problem(s) found" in str(exc_info.value)
    assert "tls file" in stderr.lower()
    assert "secret" not in stderr


# -- Unsupported URI options & certificate auth requirements ------------------


@pytest.mark.parametrize(
    "option_pair,option_name",
    [
        ("loadBalanced=true", "loadBalanced"),
        ("compressors=zlib", "compressors"),
        ("readPreference=primary", "readPreference"),
        ("tlsDisableOCSPEndpointCheck=true", "tlsDisableOCSPEndpointCheck"),
    ],
)
def test_parse_login_refuses_unsupported_uri_options_with_hint(
    tmp_path: Path,
    option_pair: str,
    option_name: str,
) -> None:
    """parse_login refuses unsupported URI options loudly while accepting all supported options."""
    ca = tmp_path / "ca.pem"
    ca.write_text("dummy", encoding="utf-8")
    supported_uri = (
        f"{SCHEME}://reader:secret@db.example.invalid/app"
        f"?ssl=true&replicaSet=rs0&authSource=admin&timeoutMS=5000&tlsCAFile={ca}"
    )
    parsed = parse_login(supported_uri)
    assert parsed.tls is True
    assert parsed.auth_source == "admin"
    assert parsed.timeout_ms == 5000
    assert parsed.tls_ca == str(ca)
    assert parsed.notes

    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?tls=true&{option_pair}"

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert option_name.lower() in str(error).lower()
    assert error.beanie_hint is not None
    assert "supported options" in error.beanie_hint.lower()
    assert "tls" in error.beanie_hint
    assert "authSource" in error.beanie_hint


def test_parse_login_refuses_existing_tls_crl_file(tmp_path: Path) -> None:
    """parse_login refuses tlsCRLFile even when the file exists because the relay does not load CRLs."""
    crl = tmp_path / "revoked.pem"
    crl.write_text("dummy", encoding="utf-8")
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?tls=true&tlsCRLFile={crl}"

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert "tlscrlfile" in str(error).lower()
    assert error.beanie_hint is not None
    assert "supported options" in error.beanie_hint.lower()


def test_parse_login_refuses_zero_timeout_ms() -> None:
    """parse_login refuses timeoutMS=0 loudly instead of silently replacing it with the default."""
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app?timeoutMS=0"

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri)

    error = exc_info.value
    assert error.beanie_code == "login"
    assert "timeoutms" in str(error).lower()
    assert error.beanie_hint is not None
    assert "above zero" in error.beanie_hint.lower() or (
        "remove" in error.beanie_hint.lower()
    )


def test_parse_login_requires_tls_and_client_cert_for_certificate_auth(
    tmp_path: Path,
) -> None:
    """MONGODB-X509 requires tls=true and tlsCertificateKeyFile."""
    no_tls = f"{SCHEME}://db.example.invalid/app?authMechanism=MONGODB-X509"
    with pytest.raises(ContainerError) as no_tls_exc:
        parse_login(no_tls)
    assert no_tls_exc.value.beanie_code == "login"
    assert "tls" in str(no_tls_exc.value).lower()
    assert no_tls_exc.value.beanie_hint is not None
    assert "tls=true" in no_tls_exc.value.beanie_hint.lower()

    no_cert = f"{SCHEME}://db.example.invalid/app?authMechanism=MONGODB-X509&tls=true"
    with pytest.raises(ContainerError) as no_cert_exc:
        parse_login(no_cert)
    assert no_cert_exc.value.beanie_code == "login"
    assert "tlscertificatekeyfile" in str(no_cert_exc.value).lower()
    assert no_cert_exc.value.beanie_hint is not None
    assert "tlscertificatekeyfile" in no_cert_exc.value.beanie_hint.lower()

    cert = tmp_path / "client.pem"
    cert.write_text("dummy", encoding="utf-8")
    valid = (
        f"{SCHEME}://db.example.invalid/app"
        f"?authMechanism=MONGODB-X509&tls=true&tlsCertificateKeyFile={cert}"
    )
    parsed = parse_login(valid)
    assert parsed.mechanism == "MONGODB-X509"
    assert parsed.tls is True
    assert parsed.tls_client_pem == str(cert)


# -- check_login error classification -----------------------------------------


class _FailingAdmin:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def command(self, _cmd: dict[str, Any]) -> Any:
        raise self._error


class _FailingClient:
    def __init__(self, error: Exception) -> None:
        self.admin = _FailingAdmin(error)
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_check_login_distinguishes_auth_command_tls_timeout_and_config_errors() -> (
    None
):
    """check_login reports distinct messages for auth failure, command refusal,
    TLS failure, timeout, and config error."""
    uri = f"{SCHEME}://reader:secret@db.example.invalid/app"

    auth_client = _FailingClient(
        OperationFailure("Authentication failed.", code=18)
    )
    auth_problem = await check_login(
        uri, client_cls=lambda *_a, **_kw: auth_client
    )
    assert auth_client.closed is True
    assert auth_problem is not None
    assert "did not answer" not in auth_problem
    assert (
        "authentication" in auth_problem.lower()
        or "password" in auth_problem.lower()
    )

    cmd_client = _FailingClient(OperationFailure("not authorized", code=13))
    cmd_problem = await check_login(
        uri, client_cls=lambda *_a, **_kw: cmd_client
    )
    assert cmd_client.closed is True
    assert cmd_problem is not None
    assert "did not answer" not in cmd_problem
    assert "13" in cmd_problem

    tls_client = _FailingClient(
        ServerSelectionTimeoutError(
            "SSL handshake failed: CERTIFICATE_VERIFY_FAILED"
        )
    )
    tls_problem = await check_login(
        uri, client_cls=lambda *_a, **_kw: tls_client
    )
    assert tls_client.closed is True
    assert tls_problem is not None
    assert "did not answer" not in tls_problem
    assert "tls" in tls_problem.lower() or "certificate" in tls_problem.lower()

    timeout_client = _FailingClient(
        ServerSelectionTimeoutError("No servers found yet")
    )
    timeout_problem = await check_login(
        uri, client_cls=lambda *_a, **_kw: timeout_client
    )
    assert timeout_client.closed is True
    assert timeout_problem is not None
    assert "did not answer" in timeout_problem

    config_problem = await check_login(
        uri,
        client_cls=lambda *_a, **_kw: (_ for _ in ()).throw(
            ConfigurationError("bad option secret")
        ),
    )
    assert config_problem is not None
    assert "did not answer" not in config_problem
    assert (
        "configuration" in config_problem.lower()
        or "ConfigurationError" in config_problem
    )
    assert "secret" not in config_problem

    generic_client = _FailingClient(PyMongoError("driver fault secret"))
    generic_problem = await check_login(
        uri, client_cls=lambda *_a, **_kw: generic_client
    )
    assert generic_client.closed is True
    assert generic_problem is not None
    assert "PyMongoError" in generic_problem
    assert "secret" not in generic_problem

    class _OkAdmin:
        async def command(self, _cmd: dict[str, Any]) -> dict[str, Any]:
            return {
                "authInfo": {
                    "authenticatedUsers": [{"user": "reader", "db": "app"}],
                    "authenticatedUserPrivileges": [
                        {
                            "resource": {"db": "app", "collection": ""},
                            "actions": ["find"],
                        }
                    ],
                }
            }

    class _OkClient:
        def __init__(self) -> None:
            self.admin = _OkAdmin()
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    ok_client = _OkClient()
    assert (
        await check_login(uri, client_cls=lambda *_a, **_kw: ok_client) is None
    )
    assert ok_client.closed is True


# -- URI-aware error scrubbing in parse_login ---------------------------------


def test_parse_login_scrubbing_does_not_corrupt_unrelated_error_words() -> (
    None
):
    """A password matching an English word in PyMongo's error text does not corrupt the message or leak hints."""
    uri = f"{SCHEME}://ann:option@db.example.invalid/?badoption=1"

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri)

    text = str(exc_info.value)
    assert "Unknown option" in text
    assert "[login hidden]" not in text

    no_user_uri = f"{SCHEME}://db.example.invalid:notaport/"
    with pytest.raises(ContainerError) as no_user_exc:
        parse_login(no_user_uri)
    assert "Port contains non-digit characters" in str(no_user_exc.value)


def test_parse_login_scrubs_echoed_uri_and_userinfo_including_short_passwords() -> (
    None
):
    """Echoed full URIs and user:pass@ fragments (even 1-char passwords)
    are redacted without touching unrelated words."""
    uri = f"{SCHEME}://ann:p@db.example.invalid/app"

    def echoing_parse(raw: str, *, warn: bool = False) -> dict[str, Any]:
        raise ValueError(f"Unknown option proxyhost in {raw} and ann:p@db")

    with pytest.raises(ContainerError) as exc_info:
        parse_login(uri, parse=echoing_parse)

    text = str(exc_info.value)
    assert "Unknown option proxyhost" in text
    assert "ann:p@" not in text
    assert uri not in text
    assert "[login hidden]" in text
