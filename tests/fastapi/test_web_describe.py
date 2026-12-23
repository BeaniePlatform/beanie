"""Unit tests for `beanie.web` error description helpers and handler tables."""

import pytest

from beanie.auth.starlette import _errors as _handlers
from beanie.exceptions import (
    AuthServiceUnavailableError,
    BeanieError,
    RevisionConflictError,
    TooManyAttemptsError,
)
from beanie.web import describe
from beanie.web._describe import describe_hidden, describe_refusal

pytestmark = pytest.mark.unit


class UncodedError(BeanieError):
    beanie_code = None


def test_describe_returns_message_hint_and_code_without_cause():
    cause = ValueError("database-secret-value")
    try:
        raise RevisionConflictError(
            "the document changed", hint="read it again"
        ) from cause
    except RevisionConflictError as error:
        body = describe(error)

    assert body == {
        "message": "the document changed",
        "hint": "read it again",
        "code": "revision_conflict",
    }
    assert "database-secret-value" not in str(body)


def test_describe_handles_missing_hint_and_code():
    error = UncodedError("plain error")
    assert describe(error) == {
        "message": "plain error",
        "hint": None,
        "code": None,
    }


def test_describe_hidden_hides_message_and_keeps_code():
    error = BeanieError(
        "secret internal text", hint="internal hint", code="hidden_case"
    )
    body = describe_hidden(error)
    assert body == {
        "message": "the server could not do this",
        "hint": "Ask the owner of the server to look into its log.",
        "code": "hidden_case",
    }
    assert "secret internal text" not in str(body)


def test_describe_refusal_uses_public_text_and_hint():
    unavailable = AuthServiceUnavailableError(
        "idp 10.0.0.5 refused connection"
    )
    body = describe_refusal(unavailable)
    assert body == {
        "message": AuthServiceUnavailableError.public_text,
        "hint": AuthServiceUnavailableError.public_hint,
        "code": AuthServiceUnavailableError.beanie_code,
    }
    assert "10.0.0.5" not in str(body)


def test_describe_reports_public_module():
    assert describe.__module__ == "beanie.web"


def test_every_registered_handler_class_is_a_beanie_error():
    for cls, status in _handlers.EXACT.items():
        assert issubclass(cls, BeanieError), cls
        assert 400 <= status < 600, cls
    assert BeanieError in _handlers.FALLBACK


@pytest.mark.parametrize(
    "wait, shown",
    [(12.4, "13 seconds"), (0.2, "1 second"), (5, "5 seconds")],
)
def test_too_many_attempts_rounds_up_like_retry_after_header(
    wait: float, shown: str
):
    error = TooManyAttemptsError(wait)
    assert f"try again in {shown}" in str(error)
    assert shown in (error.beanie_hint or "")
