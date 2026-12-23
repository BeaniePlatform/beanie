"""The body of an error answer, the same for every web framework."""

from __future__ import annotations

from beanie.exceptions import (
    AuthRefusedError,
    AuthServiceUnavailableError,
    BeanieError,
)

# the errors of `beanie.auth` that answer with the words of their class
PublicAnswer = AuthRefusedError | AuthServiceUnavailableError


def _body(
    message: str, hint: str | None, code: str | None
) -> dict[str, str | None]:
    """The one shape of the body of an error: `message`, `hint`, `code`."""
    return {"message": message, "hint": hint, "code": code}


def describe(error: BeanieError) -> dict[str, str | None]:
    """`message`, `hint` and `code` of an error, for a client that may read
    them (the classes that are shown in full). Never the cause of the error:
    its text can hold a value from the database."""
    return _body(str(error), error.beanie_hint, error.beanie_code)


def describe_hidden(error: BeanieError) -> dict[str, str | None]:
    """The body for an error whose text is not shown: a constant phrase, the
    stable `code` and a hint that points to the log of the server."""
    return _body(
        "the server could not do this",
        "Ask the owner of the server to look into its log.",
        error.beanie_code,
    )


def describe_refusal(error: PublicAnswer) -> dict[str, str | None]:
    """The body for a refusal of `beanie.auth` (or an outside service that is
    gone): the public text and the public hint that belong to the class (never
    the text of the error itself, which is for the log and can say more) and
    the stable `code`."""
    return _body(error.public_text, error.public_hint, error.beanie_code)
