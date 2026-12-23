"""Rules of contracts/rest.md that say what Beanie does NOT have, or what a
text must say (AUTH-GW-02, AUTH-SSO-04, DJ-SCOPE-01, REL-LIC-01). A rule that
forbids a thing is a test that the thing is not there."""

import importlib.util

import beanie.auth
from tests.support.process import REPOSITORY

REPO = REPOSITORY


def test_there_is_no_strategy_for_plain_identity_headers():
    # AUTH-GW-02 (decision 265): X-Forwarded-User and X-Forwarded-Email are
    # not credentials, and no class reads them
    names = " ".join(dir(beanie.auth)).lower()
    assert "forwarded" not in names
    assert "identityheader" not in names
    page = (REPO / "docs" / "auth" / "tokens.md").read_text(
        encoding="utf-8"
    )
    assert "There is no strategy for plain identity headers" in page
    assert "X-Forwarded-User" in page


def test_there_is_no_saml_in_the_core_and_the_docs_name_the_border():
    # AUTH-SSO-04 (decision 266)
    assert importlib.util.find_spec("beanie.auth.saml") is None
    page = (REPO / "docs" / "auth" / "sso-oidc.md").read_text(
        encoding="utf-8"
    )
    assert "SAML: use an OIDC broker" in page


def test_the_django_integration_is_not_in_the_release():
    # DJ-SCOPE-01 (decision 223): it comes in 3.1 or 3.2
    assert importlib.util.find_spec("beanie.django") is None


def test_the_license_has_the_cutoff_and_no_price_bands():
    # REL-LIC-01: the cutoff is in LICENSE, the price bands are not
    text = (REPO / "LICENSE").read_text(encoding="utf-8")
    assert "USD 10,000,000" in text
    assert "fewer than 250" in text
    for band in ("5,000", "15,000", "40,000"):
        assert band not in text.replace("10,000,000", "")
