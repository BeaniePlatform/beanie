"""Public contract of SSO presets: names, required arguments, no trust_email, and Entra multi-tenant guard."""

from __future__ import annotations

from typing import Any

import pytest

from beanie.auth import oauth
from beanie.auth.oauth import (
    OIDC,
    Auth0,
    Entra,
    GitHub,
    Google,
    GoogleWorkspace,
    Keycloak,
    Okta,
)
from beanie.exceptions import InitError, OAuthSetupError

pytestmark = pytest.mark.contract

CLIENT = {"client_id": "client-id", "client_secret": "client-secret"}
OIDC_DISCOVERY = "https://idp.example.test/.well-known/openid-configuration"
PRESET_CLASSES: dict[str, type[Any]] = {
    "Entra": Entra,
    "Okta": Okta,
    "Keycloak": Keycloak,
    "Auth0": Auth0,
    "GoogleWorkspace": GoogleWorkspace,
}


@pytest.mark.parametrize("name", tuple(PRESET_CLASSES))
def test_each_preset_is_a_public_class_of_beanie_auth_oauth(name: str) -> None:
    cls = PRESET_CLASSES[name]
    assert isinstance(cls, type)
    assert getattr(oauth, name) is cls
    assert name in oauth.__all__


@pytest.mark.parametrize(
    "factory",
    [
        lambda: Entra(
            tenant="contoso.onmicrosoft.com", trust_email=True, **CLIENT
        ),
        lambda: Okta(domain="acme.okta.com", trust_email=True, **CLIENT),
        lambda: Keycloak(
            url="https://sso.example.com",
            realm="staff",
            trust_email=True,
            **CLIENT,
        ),
        lambda: Auth0(domain="acme.eu.auth0.com", trust_email=True, **CLIENT),
        lambda: GoogleWorkspace(
            domain="example.com", trust_email=True, **CLIENT
        ),
    ],
    ids=["Entra", "Okta", "Keycloak", "Auth0", "GoogleWorkspace"],
)
def test_no_preset_can_trust_an_email(factory: Any) -> None:
    with pytest.raises(TypeError, match="trust_email"):
        factory()


def test_okta_takes_domain_client_id_and_client_secret() -> None:
    assert Okta(domain="acme.okta.com", **CLIENT).name == "okta"
    with pytest.raises(TypeError, match="domain"):
        Okta(**CLIENT)


def test_auth0_takes_domain_client_id_and_client_secret() -> None:
    assert Auth0(domain="acme.eu.auth0.com", **CLIENT).name == "auth0"
    with pytest.raises(TypeError, match="domain"):
        Auth0(**CLIENT)


def test_keycloak_takes_url_realm_client_id_and_client_secret() -> None:
    assert (
        Keycloak(url="https://sso.example.com", realm="staff", **CLIENT).name
        == "keycloak"
    )
    with pytest.raises(TypeError, match="realm"):
        Keycloak(url="https://sso.example.com", **CLIENT)
    with pytest.raises(TypeError, match="url"):
        Keycloak(realm="staff", **CLIENT)


def test_google_workspace_needs_a_domain_and_defaults_allowed_domains() -> (
    None
):
    provider = GoogleWorkspace(domain="example.com", **CLIENT)
    assert provider.name == "google-workspace"
    assert provider.allowed_domains == frozenset({"example.com"})
    with pytest.raises(TypeError, match="domain"):
        GoogleWorkspace(**CLIENT)


def test_google_workspace_accepts_allowed_domains() -> None:
    provider = GoogleWorkspace(
        domain="example.com",
        allowed_domains={"example.org"},
        **CLIENT,
    )
    assert provider.allowed_domains == frozenset(
        {"example.com", "example.org"}
    )


def test_entra_with_a_tenant_starts() -> None:
    provider = Entra(tenant="contoso.onmicrosoft.com", **CLIENT)
    assert provider.name == "entra"
    assert provider.tenant == "contoso.onmicrosoft.com"
    assert provider.multi_tenant is False


def test_entra_without_a_tenant_defaults_to_common_with_allowed_tenants() -> (
    None
):
    provider = Entra(allowed_tenants=["contoso.onmicrosoft.com"], **CLIENT)
    assert provider.name == "entra"
    assert provider.tenant == "common"
    assert provider.multi_tenant is True
    assert provider.allowed_tenants == frozenset({"contoso.onmicrosoft.com"})


def test_entra_without_a_tenant_and_without_allowed_tenants_refuses_to_start() -> (
    None
):
    with pytest.raises(InitError, match="common") as caught:
        Entra(**CLIENT)
    assert caught.value.beanie_hint
    assert "allowed_tenants" in caught.value.beanie_hint


def _build_provider(
    name: str, *, link_by_email: Any = None, omit: bool = False
) -> Any:
    extra = {} if omit else {"link_by_email": link_by_email}
    builders: dict[str, Any] = {
        "OIDC": lambda: OIDC(
            "generic",
            discovery_url=OIDC_DISCOVERY,
            **CLIENT,
            **extra,
        ),
        "Google": lambda: Google(**CLIENT, **extra),
        "GoogleWorkspace": lambda: GoogleWorkspace(
            domain="example.com", **CLIENT, **extra
        ),
        "GitHub": lambda: GitHub(**CLIENT, **extra),
        "Entra": lambda: Entra(
            tenant="contoso.onmicrosoft.com", **CLIENT, **extra
        ),
        "Okta": lambda: Okta(domain="acme.okta.com", **CLIENT, **extra),
        "Keycloak": lambda: Keycloak(
            url="https://sso.example.com",
            realm="staff",
            **CLIENT,
            **extra,
        ),
        "Auth0": lambda: Auth0(domain="acme.eu.auth0.com", **CLIENT, **extra),
    }
    return builders[name]()


ALL_PROVIDERS = (
    "OIDC",
    "Google",
    "GoogleWorkspace",
    "GitHub",
    "Entra",
    "Okta",
    "Keycloak",
    "Auth0",
)


@pytest.mark.parametrize("provider_name", ALL_PROVIDERS)
def test_every_provider_defaults_link_by_email_to_none(
    provider_name: str,
) -> None:
    provider = _build_provider(provider_name, omit=True)
    assert provider.link_by_email is None


@pytest.mark.parametrize("provider_name", ALL_PROVIDERS)
@pytest.mark.parametrize("value", [True, False, None])
def test_every_provider_accepts_link_by_email_override(
    provider_name: str, value: bool | None
) -> None:
    provider = _build_provider(provider_name, link_by_email=value)
    assert provider.link_by_email is value


@pytest.mark.parametrize("provider_name", ALL_PROVIDERS)
@pytest.mark.parametrize("bad_value", ["yes", 1, 0])
def test_every_provider_refuses_non_bool_link_by_email(
    provider_name: str, bad_value: Any
) -> None:
    with pytest.raises(OAuthSetupError) as caught:
        _build_provider(provider_name, link_by_email=bad_value)
    assert "link_by_email" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "link_by_email" in caught.value.beanie_hint
