"""Optional OAuth package imports, package exports, and missing-extra error messages."""

from __future__ import annotations

import pytest

from tests.ci.optional_imports import ROOT, raised
from tests.support.process import run_python

pytestmark = pytest.mark.unit

NO_EXTRA = """
import sys
import beanie.auth.fastapi
import beanie.auth.starlette
import beanie.auth._web
bad = [m for m in ("authlib", "joserfc") if m in sys.modules]
print(",".join(bad))
"""

MISSING_LIBRARY_CASES = [
    (
        "from beanie.auth.oauth import GoogleWorkspace\n"
        "GoogleWorkspace(domain='example.com', client_id='c', client_secret='s')._request()",
        "google",
        "google.auth",
        "auth-google",
    ),
    (
        "from beanie.auth.oauth import Okta\n"
        "Okta(domain='example.okta.com', client_id='c', client_secret='s')._okta_executor()",
        "okta_jwt_verifier",
        "okta_jwt_verifier",
        "auth-okta",
    ),
    (
        "from beanie.auth.oauth import Auth0\n"
        "Auth0(domain='example.auth0.com', client_id='c', client_secret='s')"
        "._signature_verifier('https://example.com/k')",
        "auth0",
        "auth0",
        "auth-auth0",
    ),
    (
        "from beanie.auth.oauth import Auth0\n"
        "Auth0(domain='example.auth0.com', client_id='c', client_secret='s')"
        "._verify_with_library('t', 'n', 'https://e/k')",
        "jwt",
        "jwt",
        "auth-auth0",
    ),
    (
        "from beanie.auth.oauth import Entra\n"
        "Entra(client_id='c', client_secret='s', tenant='example.onmicrosoft.com')"
        "._exchange_with_library(None)",
        "msal",
        "msal",
        "auth-entra",
    ),
]


def test_adapters_do_not_import_oauth_packages() -> None:
    done = run_python(NO_EXTRA, cwd=ROOT, isolated=False, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == ""


def test_missing_authlib_names_auth_oauth_extra() -> None:
    outcome = raised({"authlib"}, "import beanie.auth.oauth")
    assert outcome is not None
    assert outcome["kind"] == "MissingDependencyError"
    assert "beanie[auth-oauth]" in outcome["text"]


def test_oauth_exports_are_plain_module_attributes() -> None:
    from beanie.auth import oauth

    for name in oauth.__all__:
        assert name in vars(oauth), name
    assert oauth.OIDC.__name__ == "OIDC"
    assert "GitHub" in dir(oauth)


def test_unknown_oauth_attribute_raises_attribute_error() -> None:
    from beanie.auth import oauth

    missing_name = "Nothing"
    with pytest.raises(AttributeError):
        getattr(oauth, missing_name)


@pytest.mark.parametrize(
    "snippet, library, named, extra", MISSING_LIBRARY_CASES
)
def test_missing_provider_library_names_provider_extra(
    snippet: str, library: str, named: str, extra: str
) -> None:
    outcome = raised({library}, snippet)
    assert outcome is not None
    assert outcome["kind"] == "MissingDependencyError"
    assert f"pip install 'beanie[{extra}]'" in outcome["text"]
    assert f"the package {named} is not installed" in outcome["text"]
