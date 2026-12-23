"""The errors of the area `access`."""

from beanie.exceptions._core import (
    BeanieError,
    ExternalError,
    ModelError,
    NotFoundError,
    UsageError,
)


class AccessError(BeanieError):
    """
    Base class for errors raised by `beanie.platform.access`.

    Messages are written to be read by a person or by a language model, so
    they say what was refused, where, and what to do instead (`hint`).
    """

    beanie_code = "access"

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint, code=code)

    def __str__(self) -> str:
        if self.beanie_hint:
            return f"{self.message} {self.beanie_hint}"
        return self.message


class InvalidIdError(AccessError, ModelError):
    """
    A value is not the id of the model it is read for (the text of an
    ObjectId, an integer or a UUID that does not read). Pydantic checks the
    value and its `ValidationError` is the `__cause__`; where Beanie's rule is
    stricter than pydantic (an integer text with a space, a plus sign or an
    underscore, a UUID without dashes) the check is Beanie's own and there is
    no cause. It is an `AccessError` for the data service and a `ModelError`
    for a `Link`, so both old `except` clauses still catch it.
    """

    beanie_code = "invalid_id_value"


class PolicyError(AccessError):
    """An operation is refused by the active policy."""

    beanie_code = "policy"


class DatabaseRefusedError(ExternalError, AccessError):
    """
    The database refused or failed a request of the access service. The text
    is short and safe to show (the full driver error is the `__cause__`;
    the audit record has the short text too). `except ExternalError` and
    `except AccessError` both catch it, as the ODM and Frame raise the same
    `ExternalError` family.
    """

    beanie_code = "database_refused"


class PolicySettingsError(UsageError):
    """A policy is declared wrongly (a limit, a mode)."""

    beanie_code = "policy_settings"


class ExpectedCountError(PolicyError):
    """
    A write was meant for a number of documents and the filter matches
    another number, so nothing was changed. For one document it means the
    document changed between the moment it was read and the write.
    """

    beanie_code = "expected_count"

    def __init__(self, expected: int, found: int) -> None:
        self.expected = expected
        self.found = found
        super().__init__(
            f"expected {expected} matching documents but the filter "
            f"matches {found}; nothing was changed",
            hint="Check the filter, or run it as a dry run first.",
        )


class RoleNotFoundError(NotFoundError):
    """There is no role (or token preset) of this name."""

    beanie_code = "role_not_found"


class UserNotFoundError(NotFoundError):
    """There is no user of this name."""

    beanie_code = "user_not_found"


class TokenNotFoundError(NotFoundError):
    """The user has no token of this name."""

    beanie_code = "token_not_found"
