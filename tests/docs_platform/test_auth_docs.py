"""The Auth guide says what BEANI-1498 and BEANI-1496 decided.

Mutation: remove the sentence or the example named in a test from
docs/batteries/auth.md and that test fails.
"""

import re

from beanie._rights import Right
from beanie.auth import Backend, HeaderTransport
from beanie.auth.external import AWSALBStrategy, Lookup
from beanie.auth.oauth import OIDC, Entra
from beanie.auth.starlette import oauth as starlette_oauth
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "batteries" / "auth.md"
AUTH_PAGES = (
    PAGE,
    REPOSITORY / "docs" / "auth" / "sessions-and-tokens.md",
    REPOSITORY / "docs" / "auth" / "tokens.md",
    REPOSITORY / "docs" / "auth" / "sso-oidc.md",
    REPOSITORY / "docs" / "auth" / "sso-providers.md",
    REPOSITORY / "docs" / "auth" / "mfa-passkeys.md",
    REPOSITORY / "docs" / "auth" / "frameworks.md",
)


def _all_auth_text() -> str:
    return "\n\n".join(p.read_text(encoding="utf-8") for p in AUTH_PAGES)


def section(title: str) -> str:
    for page in AUTH_PAGES:
        text = page.read_text(encoding="utf-8")
        match = re.search(
            rf"^(#+) {re.escape(title)}\n(.*?)(?=^#{{1,6}} |\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        )
        if match is not None:
            return match.group(2)
    raise AssertionError(f"no section {title!r} in the Auth guides")


def test_the_guide_says_who_owns_the_delivery_of_a_reset():
    body = section("Delivery of reset and verification messages")
    assert "`request_reset`" in body
    assert "`request_verification`" in body
    assert "wait for your hook" in body
    assert "await queue.enqueue(" in body
    assert '{"status": "accepted"}' in body
    assert "await auth.request_reset(" in body
    assert "retries" in body


def test_the_guide_says_what_the_session_challenge_means():
    body = section("The Session challenge")
    assert "`WWW-Authenticate: Session`" in body
    assert "cookie" in body
    assert "no standard scheme" in body
    assert "FastAPI" in body
    assert "Starlette" in body


def test_the_guide_explains_the_credential_source_of_a_header_backend():
    body = section("Where a header credential comes from")
    assert '`credential_source="gateway"`' in body
    assert '`credential_source="client"`' in body
    assert "`AuthSetupError`" in body
    assert "HTTP Basic" in body


def test_the_guide_says_what_a_rotation_does_to_the_panel():
    body = section("Secrets and their rotation")
    assert "come from `current` only" in body
    assert "refused once with the CSRF error" in body


def test_the_guide_has_no_previous_secrets_argument_of_mfa_in_an_example():
    text = _all_auth_text()
    assert "previous_secrets=[" not in text


def test_the_guide_says_a_reset_needs_a_collection_that_answers_a_write():
    body = section("Links: reset, verify, magic link")
    assert "`w=0` `reset_password` raises `UsageError`" in body
    assert "before the password is hashed" in body
    assert "makes it return `None`" in body


def test_the_guide_says_a_password_change_is_one_write():
    body = section("Links: reset, verify, magic link")
    assert "written together in one write" in body
    assert "run once per change" in body


def test_the_guide_and_oauth_routes_docstring_document_error_handlers():
    starlette_import = re.compile(r"beanie\.auth\.starlette\b(?!\.oauth)")
    json_errors = re.compile(
        r"(?:structured\s+)?JSON\s+error(?:\s+responses?)?", re.IGNORECASE
    )

    body = section("The routes")
    assert "oauth_routes" in body
    assert "add_beanie_error_handlers(app)" in body
    assert starlette_import.search(body)
    assert json_errors.search(body)

    module_doc = " ".join((starlette_oauth.__doc__ or "").split())
    func_doc = " ".join((starlette_oauth.oauth_routes.__doc__ or "").split())
    for doc in (module_doc, func_doc):
        assert "add_beanie_error_handlers(app)" in doc
        assert starlette_import.search(doc)
        assert json_errors.search(doc)


def test_the_guide_documents_per_provider_link_by_email_override():
    login_body = section("Login with a provider")
    assert "`link_by_email: bool | None = None`" in login_body
    assert "inherits `Auth`'s `LinkPolicy.link_by_email`" in login_body
    assert "`False` disables automatic e-mail linking" in login_body
    assert "`True` enables it for that provider" in login_body

    emails_body = section("Who is who: accounts and e-mails")
    assert "link_by_email=False" in emails_body
    assert "link_by_email=True" in emails_body
    assert "partner" in emails_body

    # Execute the documented provider configuration example
    corporate = Entra(
        tenant="contoso.onmicrosoft.com",
        client_id="client-id",
        client_secret="client-secret",
    )
    partner = OIDC(
        "partner",
        discovery_url="https://partner.example.com/.well-known/openid-configuration",
        client_id="client-id",
        client_secret="client-secret",
        link_by_email=False,
    )
    assert corporate.link_by_email is None
    assert partner.link_by_email is False


def test_the_guide_documents_aws_alb_strategy_recipe():
    text = _all_auth_text()
    assert "**AWS ALB**" in text
    assert "AWSALBStrategy(" in text
    assert "x-amzn-oidc-data" in text
    assert "expected_signer=" in text
    assert "AWS ALB** (header `x-amzn-oidc-data`" in text
    assert "is not supported yet" not in text

    # Execute the documented AWS ALB gateway backend recipe.
    arn = (
        "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
        "loadbalancer/app/my-alb/1234567890abcdef"
    )
    backend = Backend(
        HeaderTransport("x-amzn-oidc-data"),
        AWSALBStrategy(
            region="us-east-1",
            expected_signer=arn,
            user=Lookup("aws-alb"),
            scopes=(Right.READ, Right.EDIT),
        ),
        credential_source="gateway",
    )
    assert backend.credential_source == "gateway"
    assert isinstance(backend.strategy, AWSALBStrategy)
    assert (
        backend.strategy.key_base_url
        == "https://public-keys.auth.elb.us-east-1.amazonaws.com"
    )


def test_the_guide_documents_passkeys_and_runs_setup_example():
    body = section("Passkeys (WebAuthn)")
    for token in (
        'pip install "beanie[auth-passkeys]"',
        "PasskeySettings",
        "PasskeyCredential",
        "PasskeyChallenge",
        "PasskeyChallengeOptions",
        "PasskeyAuthentication",
        "PasskeyError",
        "passkey_registration_begin",
        "passkey_registration_complete",
        "passkey_authentication_begin",
        "passkey_authentication_complete",
        "passkey_list",
        "passkey_remove",
    ):
        assert token in body

    errors_body = section("Who is to blame: the error tree")
    assert "`PasskeyError`" in errors_body
    assert "`passkey_failed`" in errors_body

    # Execute the documented MFA + PasskeySettings setup example
    from beanie.auth import (
        MFA,
        Auth,
        MFARealm,
        PasskeySettings,
        Secrets,
        User,
    )

    auth = Auth(
        user_model=User,
        secrets=Secrets(current="k" * 40),
        mfa=MFARealm.required(),
    )
    settings = PasskeySettings(
        rp_id="example.com",
        origins=["https://example.com"],
    )
    mfa = MFA(auth, issuer="Acme", passkeys=settings)
    assert mfa.issuer == "Acme"
    assert settings.rp_id == "example.com"
    assert settings.origins == ("https://example.com",)


def test_the_guide_documents_create_role_in_roles_in_the_database():
    text = PAGE.read_text(encoding="utf-8")
    start = text.index("### Roles in the database\n")
    end = text.index("\n### Your own authorizer\n", start)
    body = text[start:end]
    assert (
        'await auth.create_role('
        'Role(name="support", rights=frozenset({Post.READ}))'
        ')'
        in body
    )
    assert "`create_role` is atomic and insert-only" in body
    assert "`RoleConflictError`" in body
    assert "`DuplicateKeyError`" in body
    assert "`ADMINISTRATOR`" in body
    assert "`right_types`" in body
    assert "`create_role` and `save_role` work at once in this process" in body
