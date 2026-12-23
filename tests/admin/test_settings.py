"""Unit tests for AdminSettings validation and frozen Pydantic admin input models."""

from __future__ import annotations

from typing import Any

import click
import pytest
from pydantic import BaseModel, ValidationError

from beanie.exceptions import AccessError
from beanie.executors import _admin_server as admin
from beanie.executors._config import META_KEY
from beanie.platform.access import Principal, RunMode
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.admin import AdminConfig
from tests.support.admin import SERVER_SECRET
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.unit


def _context(**given: Any) -> click.Context:
    ctx = click.Context(admin.admin_command)
    ctx.meta[META_KEY] = given
    return ctx


def test_admin_settings_defaults_are_in_one_place(monkeypatch: Any) -> None:
    for name in (
        admin.SECRET_ENV,
        admin.NOTEBOOK_URI_ENV,
        admin.NOTEBOOK_RUNNER_TOKEN_ENV,
        admin.NOTEBOOK_GATEWAY_TOKEN_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    settings = admin.AdminSettings.from_context(_context())
    assert settings.notebook_timeout == 600.0
    assert settings.assistant_auto_limit == 10
    assert settings.analysis_max_rows == 1000
    assert settings.approval_rejected_days == 30
    assert settings.approval_default_role == "viewer"
    assert settings.secret_env == admin.SECRET_ENV
    assert settings.allowed_hosts == ()
    assert settings.notebook_uri is None
    assert settings.proxy_headers is False
    assert settings.forwarded_allow_ips is None


def test_admin_settings_reads_values_from_context() -> None:
    ctx = _context(
        analysis_max_rows=5,
        secret_env="MY_SECRET",
        tls_cert="c",
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5,10.0.0.6",
    )
    settings = admin.AdminSettings.from_context(ctx)
    assert settings.analysis_max_rows == 5
    assert settings.secret_env == "MY_SECRET"
    assert settings.proxy_headers is True
    assert settings.forwarded_allow_ips == "10.0.0.5,10.0.0.6"


@pytest.mark.parametrize(
    "given, text",
    [
        ({"analysis_max_rows": 0}, "analysis_max_rows must be 1 or more"),
        ({"assistant_auto_limit": 0}, "assistant_auto_limit must be 1"),
        ({"approval_days": 0}, "approval_days must be 1 or more"),
        ({"mcp_url": "nope"}, "mcp_url must be an address"),
    ],
)
def test_invalid_admin_settings_are_refused(
    given: dict[str, Any], text: str
) -> None:
    ctx = _context(**given)
    settings = admin.AdminSettings.from_context(ctx)
    with pytest.raises(click.ClickException, match=text):
        settings.check(ctx, server=False, host=LOCALHOST)


@pytest.mark.parametrize(
    "given, text",
    [
        ({"tls_cert": "c"}, "cert and key go together"),
        ({"forwarded_allow_ips": "1.2.3.4"}, "only works together"),
    ],
)
def test_invalid_network_settings_are_refused(
    given: dict[str, Any], text: str
) -> None:
    ctx = _context(**given)
    settings = admin.AdminSettings.from_context(ctx)
    with pytest.raises(click.ClickException, match=text):
        settings.secret_for(server=False, host=LOCALHOST, connection=None)


def test_local_mode_check_requires_loopback() -> None:
    ctx = _context()
    settings = admin.AdminSettings.from_context(ctx)
    with pytest.raises(click.ClickException, match="loopback only"):
        settings.check(ctx, server=False, host="panel.example")


def test_wildcard_trusted_proxies_warns_and_named_list_is_quiet(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ctx = _context(proxy_headers=True, forwarded_allow_ips="*")
    admin.AdminSettings.from_context(ctx).secret_for(
        server=False, host=LOCALHOST, connection=None
    )
    assert "warning: '*' believes the X-Forwarded-*" in capsys.readouterr().err

    named_ctx = _context(proxy_headers=True, forwarded_allow_ips="10.0.0.1")
    admin.AdminSettings.from_context(named_ctx).secret_for(
        server=False, host=LOCALHOST, connection=None
    )
    assert capsys.readouterr().err == ""


def test_local_mode_secret_for_returns_empty_and_secure_cookies(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv(admin.SECRET_ENV, raising=False)
    monkeypatch.delenv("BEANIE_ADMIN_SECRET", raising=False)
    settings = admin.AdminSettings.from_context(_context())
    assert settings.secret_for(
        server=False, host=LOCALHOST, connection=None
    ) == ("", True, None)


def test_server_mode_secret_for_validates_length_env_and_tls(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv(admin.SECRET_ENV, "short")
    settings = admin.AdminSettings.from_context(_context())
    with pytest.raises(click.ClickException, match="at least 32"):
        settings.secret_for(server=True, host=LOCALHOST, connection=None)

    monkeypatch.delenv(admin.SECRET_ENV, raising=False)
    monkeypatch.setenv("BEANIE_ADMIN_SECRET", SERVER_SECRET)
    assert settings.secret_for(
        server=False, host=LOCALHOST, connection=None
    ) == ("", True, None)
    with pytest.raises(click.ClickException, match="BEANIE_SECRET"):
        settings.secret_for(server=True, host=LOCALHOST, connection=None)

    monkeypatch.delenv("MY_SECRET", raising=False)
    named = admin.AdminSettings.from_context(_context(secret_env="MY_SECRET"))
    with pytest.raises(click.ClickException, match="MY_SECRET"):
        named.secret_for(server=True, host=LOCALHOST, connection=None)

    monkeypatch.setenv(admin.SECRET_ENV, SERVER_SECRET)
    with pytest.raises(click.ClickException, match="plain HTTP"):
        settings.secret_for(server=True, host="panel.example", connection=None)


@pytest.mark.parametrize("cls", [CollectionRules, Principal, AdminConfig])
def test_input_models_are_frozen_and_forbid_extra_keys(
    cls: type[BaseModel],
) -> None:
    assert issubclass(cls, BaseModel)
    assert cls.model_config.get("frozen") is True
    assert cls.model_config.get("extra") == "forbid"


def test_unknown_keys_and_wrong_types_raise_pydantic_validation_error() -> (
    None
):
    with pytest.raises(ValidationError, match="colour"):
        AdminConfig.model_validate({"colour": "red"})
    with pytest.raises(ValidationError, match="colour"):
        Principal.model_validate({"name": "ann", "colour": "red"})
    with pytest.raises(ValidationError, match="colour"):
        CollectionRules.model_validate({"colour": "red"})

    with pytest.raises(ValidationError, match="default_limit"):
        AdminConfig.model_validate({"default_limit": "many"})
    with pytest.raises(ValidationError, match="local"):
        Principal.model_validate({"name": "ann", "local": "not-a-bool"})


def test_admin_config_is_immutable_and_copied_with_model_copy() -> None:
    config = AdminConfig(run=RunMode.SERVER, secret=SERVER_SECRET)
    with pytest.raises(ValidationError):
        config.title = "other"  # frozen model refuses assignment
    other = config.model_copy(update={"title": "Mine"})
    assert other.title == "Mine"
    assert config.title == "Beanie admin"


def test_a_wrong_mode_or_run_is_a_validation_error() -> None:
    with pytest.raises(ValidationError, match="mode"):
        AdminConfig.model_validate({"mode": "everything"})
    with pytest.raises(ValidationError, match="run"):
        AdminConfig.model_validate({"run": "elsewhere"})

    with pytest.raises(AccessError, match="not empty") as empty_user:
        Principal(name=" ")
    assert "Principal" in empty_user.value.beanie_hint
