"""Auth public input boundary models are frozen Pydantic models with extra='forbid'."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from beanie.auth import (
    Credential,
    ImportedUser,
    LinkPolicy,
    ProviderIdentity,
    RequestInfo,
    RoleSync,
    Session,
)
from beanie.auth.external import Create, Lookup
from beanie.auth.oauth import Assurance, OAuthProof
from beanie.exceptions import AuthSetupError, JWTSetupError, OAuthSetupError

pytestmark = pytest.mark.unit


def _assert_hint(error: Any, *expected: str) -> str:
    assert expected, "_assert_hint requires at least one expected keyword"
    hint = error.beanie_hint
    assert isinstance(hint, str), (
        f"expected actionable beanie_hint on {type(error).__name__}({error!r}), "
        f"got {hint!r}"
    )
    assert hint[:1].isupper(), f"hint must start with capital letter: {hint!r}"
    assert hint.rstrip().endswith((".", "?", "!")), (
        f"hint must end with sentence punctuation: {hint!r}"
    )
    lowered = hint.lower()
    for term in expected:
        assert term.lower() in lowered, (
            f"expected {term!r} in beanie_hint={hint!r} "
            f"for {type(error).__name__}({error!r})"
        )
    return hint


AUTH_INPUT_MODELS: list[tuple[type[Any], dict[str, Any], str, Any]] = [
    (
        Credential,
        {"value": "tok-1", "transport": "bearer"},
        "transport",
        "cookie",
    ),
    (
        RequestInfo,
        {"headers": {"X-Test": "1"}, "cookies": {"sid": "abc"}},
        "address",
        "127.0.0.1",
    ),
    (
        ImportedUser,
        {"identifiers": {"email": "ann@example.com"}},
        "is_active",
        False,
    ),
    (
        LinkPolicy,
        {"create": True, "link_by_email": False},
        "create",
        False,
    ),
    (
        ProviderIdentity,
        {"provider": "google", "subject": "sub-1"},
        "email",
        "ann@example.com",
    ),
    (
        RoleSync,
        {"managed": frozenset({"editor"}), "granted": frozenset({"editor"})},
        "granted",
        frozenset(),
    ),
    (
        Session,
        {"idle": timedelta(minutes=30), "absolute": timedelta(hours=8)},
        "idle",
        timedelta(minutes=10),
    ),
    (
        Create,
        {"provider": "idp"},
        "provider",
        "other",
    ),
    (
        Lookup,
        {"provider": "idp"},
        "provider",
        "other",
    ),
    (
        Assurance,
        {"factors": 2, "max_age": timedelta(minutes=15)},
        "factors",
        1,
    ),
    (
        OAuthProof,
        {
            "code": "code-1",
            "redirect_uri": "https://app.example/cb",
            "nonce": "nonce-1",
            "code_verifier": "verifier-1",
        },
        "redirect_uri",
        "https://other.example/cb",
    ),
]


@pytest.mark.parametrize(
    "cls, kwargs, field_name, new_value",
    AUTH_INPUT_MODELS,
    ids=[entry[0].__name__ for entry in AUTH_INPUT_MODELS],
)
def test_auth_input_model_is_frozen_pydantic_model_forbidding_extras(
    cls: type[Any],
    kwargs: dict[str, Any],
    field_name: str,
    new_value: Any,
) -> None:
    assert issubclass(cls, BaseModel)
    assert not dataclasses.is_dataclass(cls)
    assert cls.model_config.get("frozen") is True
    assert cls.model_config.get("extra") == "forbid"

    instance = cls(**kwargs)

    with pytest.raises(ValidationError):
        cls(**kwargs, unknown_extra_field="unexpected")

    with pytest.raises(ValidationError):
        setattr(instance, field_name, new_value)


def test_credential_and_oauth_proof_hide_secret_fields_in_repr() -> None:
    cred = Credential(value="super-secret-token", transport="bearer")
    assert "super-secret-token" not in repr(cred)

    proof = OAuthProof(
        code="secret-code",
        redirect_uri="https://app.example/cb",
        nonce="secret-nonce",
        code_verifier="secret-verifier",
    )
    rendered = repr(proof)
    assert "secret-code" not in rendered
    assert "secret-nonce" not in rendered
    assert "secret-verifier" not in rendered
    assert "https://app.example/cb" in rendered


@pytest.mark.parametrize(
    "kwargs, match, hint_term",
    [
        (
            {"idle": timedelta(0)},
            r"Session\.idle",
            "timedelta",
        ),
        (
            {"absolute": timedelta(0)},
            r"Session\.absolute",
            "timedelta",
        ),
        (
            {"idle": timedelta(seconds=-1)},
            r"Session\.idle",
            "timedelta",
        ),
        (
            {"absolute": timedelta(seconds=-1)},
            r"Session\.absolute",
            "timedelta",
        ),
        (
            {"idle": timedelta(hours=5), "absolute": timedelta(hours=1)},
            r"Session\.idle",
            "absolute",
        ),
    ],
    ids=[
        "zero-idle",
        "zero-absolute",
        "negative-idle",
        "negative-absolute",
        "idle-exceeds-absolute",
    ],
)
def test_session_domain_validation_errors_and_hints(
    kwargs: dict[str, Any],
    match: str,
    hint_term: str,
) -> None:
    with pytest.raises(AuthSetupError, match=match) as caught:
        Session(**kwargs)
    _assert_hint(caught.value, hint_term)


@pytest.mark.parametrize(
    "kwargs, match, hint_term",
    [
        ({"factors": True}, "factors", "factors"),
        ({"factors": False}, "factors", "factors"),
        ({"factors": -1}, "factors", "factors"),
        ({"factors": 3}, "factors", "factors"),
        ({"max_age": timedelta(seconds=-1)}, "max_age", "max_age"),
    ],
    ids=["bool-true", "bool-false", "negative-factors", "too-high", "neg-age"],
)
def test_assurance_domain_validation_errors_and_hints(
    kwargs: dict[str, Any],
    match: str,
    hint_term: str,
) -> None:
    with pytest.raises(OAuthSetupError, match=match) as caught:
        Assurance(**kwargs)
    _assert_hint(caught.value, hint_term)


@pytest.mark.parametrize(
    "cls, kwargs, match, hint_term",
    [
        (Lookup, {"provider": ""}, "provider", "provider"),
        (Lookup, {"provider": "x" * 41}, "provider", "provider"),
        (Create, {"provider": ""}, "provider", "provider"),
        (Create, {"provider": "x" * 41}, "provider", "provider"),
        (
            Create,
            {"provider": "idp", "groups_claim": "groups"},
            "groups_claim",
            "group_roles",
        ),
        (
            Create,
            {"provider": "idp", "group_roles": {}},
            "group_roles",
            "group_roles",
        ),
        (
            Create,
            {"provider": "idp", "keep_last_administrator": True},
            "group_roles",
            "group_roles",
        ),
    ],
    ids=[
        "lookup-empty",
        "lookup-too-long",
        "create-empty",
        "create-too-long",
        "create-groups-claim-without-roles",
        "create-empty-group-roles",
        "create-keep-last-admin-without-roles",
    ],
)
def test_lookup_and_create_domain_validation_errors_and_hints(
    cls: type[Any],
    kwargs: dict[str, Any],
    match: str,
    hint_term: str,
) -> None:
    with pytest.raises(JWTSetupError, match=match) as caught:
        cls(**kwargs)
    _assert_hint(caught.value, hint_term)


@pytest.mark.parametrize("cls", [Lookup, Create], ids=["Lookup", "Create"])
def test_lookup_and_create_reject_duplicate_and_missing_provider(
    cls: type[Any],
) -> None:
    with pytest.raises(TypeError, match="multiple values"):
        cls("a", provider="b")

    with pytest.raises(ValidationError):
        cls()

    assert cls("idp").provider == "idp"
    validated = cls.model_validate({"provider": "idp"})
    assert validated.provider == "idp"


def test_session_model_validate_runs_policy_check() -> None:
    validated = Session.model_validate(
        {"idle": timedelta(minutes=30), "absolute": timedelta(hours=2)}
    )
    assert validated.idle == timedelta(minutes=30)
    with pytest.raises(ValidationError):
        Session.model_validate(
            {"idle": timedelta(hours=3), "absolute": timedelta(hours=1)}
        )


def test_provider_identity_supports_model_copy_update() -> None:
    identity = ProviderIdentity(provider="google", subject="sub-42")
    sync = RoleSync(
        managed=frozenset({"editor"}),
        granted=frozenset({"editor"}),
    )
    updated = identity.model_copy(update={"role_sync": sync})
    assert updated.role_sync == sync
    assert identity.role_sync is None


def test_request_info_header_lookup_is_case_insensitive() -> None:
    info = RequestInfo(
        headers={"User-Agent": "TestBrowser/1.0", "X-Custom": "val"},
        cookies={"beanie_session": "tok"},
        address="10.0.0.1",
    )
    assert info.header("user-agent") == "TestBrowser/1.0"
    assert info.header("X-CUSTOM") == "val"
    assert info.header("missing") is None
    assert info.user_agent == "TestBrowser/1.0"
