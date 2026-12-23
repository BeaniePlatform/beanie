"""Contract tests for JWT lifecycle promises in docstrings and docs."""

import inspect

import pytest

from beanie.auth import Auth
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

AUTH_DOCS = REPOSITORY / "docs" / "auth" / "sessions-and-tokens.md"
TOKENS_DOCS = REPOSITORY / "docs" / "auth" / "tokens.md"


def test_set_password_docstring_states_jwt_revocation_limits() -> None:
    text = " ".join((inspect.getdoc(Auth.set_password) or "").split())
    assert "stolen one stops working at once" not in text
    assert "stored" in text
    assert "JWT access token" in text
    assert "tokens_valid_after" in text
    assert "whole seconds" in text
    assert "same second" in text
    assert "revoke_jwt" in text


def test_auth_docs_warn_about_jwt_same_second_window() -> None:
    text = " ".join(AUTH_DOCS.read_text(encoding="utf8").split())
    start = text.index("To change a password use")
    paragraph = text[start : start + 1400]
    assert "JWT access token" in paragraph
    assert "tokens_valid_after" in paragraph
    assert "the same second" in paragraph


def test_auth_docs_state_deny_list_is_off_by_default() -> None:
    text = " ".join(TOKENS_DOCS.read_text(encoding="utf8").split())
    assert "The deny list is off by default" in text
    assert "instant revoke is what the ordinary (opaque) tokens give" in text
