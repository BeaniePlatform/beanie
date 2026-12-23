"""Auth requires an explicit mfa= MFARealm at construction time."""

import pytest

from beanie.auth import Auth, Identifier, Token, User
from beanie.exceptions import AuthSetupError

pytestmark = pytest.mark.unit


class SetupMember(User):
    pass


class SetupIdentifier(Identifier):
    pass


class SetupToken(Token):
    pass


def test_omitted_mfa_raises_auth_setup_error_with_hint() -> None:
    with pytest.raises(AuthSetupError) as caught:
        Auth(
            user_model=SetupMember,
            identifier_model=SetupIdentifier,
            token_model=SetupToken,
        )
    assert "mfa" in str(caught.value).lower()
    hint = caught.value.beanie_hint or ""
    assert "MFARealm.required()" in hint
    assert "MFARealm.disabled()" in hint


def test_explicit_mfa_none_raises_auth_setup_error_with_hint() -> None:
    with pytest.raises(AuthSetupError) as caught:
        Auth(
            user_model=SetupMember,
            identifier_model=SetupIdentifier,
            token_model=SetupToken,
            mfa=None,
        )
    assert "mfa" in str(caught.value).lower()
    hint = caught.value.beanie_hint or ""
    assert "MFARealm.required()" in hint
    assert "MFARealm.disabled()" in hint
