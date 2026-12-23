"""
Login with a provider: the redirect, the callback and the checks, for any
OpenID Connect provider. Needs the extra `beanie[auth-oauth]`.

Everything is imported when the package is. A missing package of the extra
gives a message that names the extra. What the plain adapters need for token
answers does not live here: see `beanie.auth._web`.
"""

from __future__ import annotations

from beanie._optional import missing

try:
    from beanie.auth.oauth._assurance import Assurance
    from beanie.auth.oauth._auth0 import Auth0
    from beanie.auth.oauth._codes import (
        ACCESS_DENIED,
        CANCELLED,
        CODES,
        PROVIDER_ERROR,
        SESSION_EXPIRED,
    )
    from beanie.auth.oauth._entra import Entra
    from beanie.auth.oauth._flow import AuthorizationRequest, OAuthProof
    from beanie.auth.oauth._github import GitHub
    from beanie.auth.oauth._google import Google
    from beanie.auth.oauth._google_workspace import GoogleWorkspace
    from beanie.auth.oauth._keycloak import Keycloak
    from beanie.auth.oauth._logout import LogoutRequest
    from beanie.auth.oauth._oidc import OIDC
    from beanie.auth.oauth._okta import Okta
    from beanie.auth.oauth._service import (
        Begun,
        Finished,
        OAuthService,
    )
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-oauth") from error

__all__ = [
    "ACCESS_DENIED",
    "CANCELLED",
    "CODES",
    "OIDC",
    "PROVIDER_ERROR",
    "SESSION_EXPIRED",
    "Assurance",
    "Auth0",
    "AuthorizationRequest",
    "Begun",
    "Entra",
    "Finished",
    "GitHub",
    "Google",
    "GoogleWorkspace",
    "Keycloak",
    "LogoutRequest",
    "OAuthProof",
    "OAuthService",
    "Okta",
]
