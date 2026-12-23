"""The errors of the area `auth`."""

import math
from typing import Any, Final

from beanie.exceptions._core import (
    BeanieError,
    ExternalError,
    UsageError,
)

CANCELLED: Final = "cancelled"
SESSION_EXPIRED: Final = "session_expired"
PROVIDER_ERROR: Final = "provider_error"
ACCESS_DENIED: Final = "access_denied"

CODES: Final = (CANCELLED, SESSION_EXPIRED, PROVIDER_ERROR, ACCESS_DENIED)

# the status of the answer to a token client: the same for the same code,
# whatever the reason behind it
OAUTH_STATUS: Final = {
    CANCELLED: 400,
    SESSION_EXPIRED: 400,
    PROVIDER_ERROR: 502,
    ACCESS_DENIED: 403,
}


class AuthError(BeanieError):
    """
    Base of the errors of beanie.auth. Three branches say who is to blame:
    `AuthSetupError` (the operator, a wrong setup), `AuthRefusedError` (a person
    or a client, a refused request) and `AuthServiceUnavailableError` (an outside service).
    """

    beanie_code = "auth"


class _PublicAnswer:
    """
    What an error of `beanie.auth` says to a client: the HTTP `status`, the
    `public_text` and the `public_hint` that may be read (the text of the
    error itself is for the log and can say more) and the headers of the
    answer. One description function (`beanie.web.describe_refusal`) reads
    these, whatever the web framework.
    """

    status: int = 400
    public_text: str = "the request is refused"
    # None when there is nothing to tell
    public_hint: str | None = None

    def response_headers(self) -> dict[str, str]:
        """The headers of the answer (`Retry-After`, `WWW-Authenticate`)."""
        return {}


class AuthRefusedError(_PublicAnswer, AuthError):
    """
    A person or a client is refused: a wrong code, too many attempts, a
    change that needs the password again. `status` is the HTTP status of the
    answer: the class says it, and a refusal that has no fixed status takes it
    as the argument `status`.
    """

    beanie_code = "auth_refusal"

    def __init__(
        self,
        message: str = "",
        *,
        hint: str | None = None,
        code: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message, hint=hint, code=code)
        if status is not None:
            self.status = status


class AuthExplainedRefusalError(AuthRefusedError):
    """
    A refusal whose own text and hint are made for the client (what to send,
    how long to wait), so the answer shows them as they are. The text of the
    other refusals is for the log and never goes to the client.
    """

    beanie_code = "auth_explained_refusal"

    def __init__(
        self,
        message: str = "",
        *,
        hint: str | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint, code=code)
        if message:
            self.public_text = message
        if hint:
            self.public_hint = hint


class AuthServiceUnavailableError(_PublicAnswer, AuthError, ExternalError):
    """
    An outside service that Auth needs cannot be reached. Fail closed. The
    answer is a 503 with the public text of the class; `retry_after` (seconds)
    is the wait that is known, and then the answer has `Retry-After`.
    """

    beanie_code = "auth_service_unavailable"
    status = 503
    public_text = "the service is not available"
    public_hint = "Try again later."

    def __init__(
        self,
        message: str = "",
        *,
        hint: str | None = None,
        code: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, hint=hint, code=code)
        self.retry_after = retry_after

    def response_headers(self) -> dict[str, str]:
        if self.retry_after is None:
            return {}
        return {"Retry-After": str(retry_seconds(self.retry_after))}


class LogoutTokenError(AuthRefusedError):
    """
    A back-channel logout token is not acceptable (its claims are wrong); the
    text says why. The route turns it into 400.
    """

    beanie_code = "logout_token"
    status = 400
    public_text = "the logout token is not acceptable"


class WeakPasswordError(AuthExplainedRefusalError):
    """A password does not follow the policy."""

    beanie_code = "weak_password"
    status = 422
    public_hint = "Choose a password that follows the password policy."


class IdentifierError(AuthExplainedRefusalError):
    """A login name (e-mail, username, phone, ...) is not valid."""

    beanie_code = "identifier"
    status = 422
    public_hint = "Send a login name of the kind this sign-in accepts."


class IdentifierTakenError(AuthRefusedError):
    """Another user already has this identifier."""

    beanie_code = "identifier_taken"
    status = 409
    public_text = "this identifier is taken"


class IdentityConflictError(AuthRefusedError):
    """A provider account cannot be linked or used as asked."""

    beanie_code = "identity_conflict"
    status = 409
    public_text = "this account cannot be linked"


class TokenError(AuthRefusedError):
    """A JWT is not valid: the message says why."""

    beanie_code = "token"
    status = 401
    public_text = "the token is not valid"


class TokenExpiredError(TokenError):
    """A token that is well made and whose `exp` has passed."""

    beanie_code = "token_expired"


class TokenReusedError(AuthRefusedError):
    """
    A refresh token that was already used came again. Somebody holds a
    stolen copy, so every token of that login was revoked.
    """

    beanie_code = "token_reused"
    status = 401
    public_text = "the token is no longer valid"


def retry_seconds(wait: float) -> int:
    """
    Round a wait in seconds up to whole seconds, at least one: the number in
    the text of `TooManyAttemptsError` and in the `Retry-After` header.
    """
    return max(1, math.ceil(wait))


class TooManyAttemptsError(AuthExplainedRefusalError):
    """Too many wrong passwords. Try again after `wait` seconds."""

    beanie_code = "too_many_attempts"
    status = 429

    def __init__(self, wait: float) -> None:
        seconds = retry_seconds(wait)
        unit = "second" if seconds == 1 else "seconds"
        super().__init__(
            f"too many attempts, try again in {seconds} {unit}",
            hint=f"Wait {seconds} {unit}, then try again.",
        )
        self.wait = wait

    def response_headers(self) -> dict[str, str]:
        return {"Retry-After": str(retry_seconds(self.wait))}


class ReauthenticationRequiredError(AuthRefusedError):
    """
    A change that adds a way to sign in (linking a provider account) needs the
    password again, or a login of the last minutes for a person who has no
    password. A borrowed session must not add its own way in.
    """

    beanie_code = "reauthentication_required"
    status = 403
    public_text = "the password is needed again"
    public_hint = "Send the password again, or sign in again if you have none."


class SecondFactorRequiredError(AuthRefusedError):
    """
    The person has a second factor and it was not proved. `pending` is the
    signed value that the second step needs (the code goes with it).
    """

    beanie_code = "second_factor_required"
    status = 403
    public_text = "a second factor is needed"

    def __init__(self, pending: str) -> None:
        super().__init__("a second factor is needed to log in")
        self.pending = pending


class WrongCodeError(AuthRefusedError):
    """The code of the second factor is not right. The wrong code is counted."""

    beanie_code = "wrong_code"
    status = 403
    public_text = "the code is not right"


class MFAStateError(AuthRefusedError):
    """The second factor is not in the state the change needs: already
    turned on, nothing to confirm, or not enrolled."""

    beanie_code = "mfa_state"
    status = 409
    public_text = "the second factor is not in the right state for this"


class PasskeyError(AuthRefusedError):
    """Passkey (WebAuthn) registration or authentication verification failed."""

    beanie_code = "passkey_failed"
    status = 403
    public_text = "passkey verification failed"


class LastSignInMethodError(AuthRefusedError):
    """The change would leave the person with no way to sign in."""

    beanie_code = "last_sign_in_method"
    status = 409
    public_text = "this is the only way to sign in"


class AuthSetupError(AuthError, UsageError):
    """A wrong argument or a wrong setup of `Auth` or of an adapter."""

    beanie_code = "auth_setup"


class UnsupportedHashError(AuthSetupError):
    """A stored hash is of a format whose package is not installed."""

    beanie_code = "unsupported_hash"


class _SignedLinkTooLongError(AuthSetupError):
    """The encoded signed link exceeds the reader's size limit."""


class JWTSetupError(AuthSetupError):
    """A wrong argument or setup of JWT keys, `JWTConfig` or a JWKS."""

    beanie_code = "jwt_setup"


class RoleDefinitionError(AuthSetupError):
    """The roles are wrong: a cycle, an unknown parent, an authorizer that
    does not list rights."""

    beanie_code = "role_definition"


class RoleConflictError(RoleDefinitionError):
    """Two edits of the roles overlapped and this one lost. Nothing of it is
    kept; read the roles again and repeat the edit."""

    beanie_code = "role_conflict"


class ImportInterruptedError(AuthServiceUnavailableError):
    """An import stopped because the database failed (a lost connection, a
    timeout), not because of a row. `report` holds what was done before,
    `source_id` names the record that was being written: its state is
    uncertain, so look at it before you start again. The rows after it were
    not tried."""

    beanie_code = "import_interrupted"

    def __init__(
        self,
        message: str,
        *,
        report: Any,
        source_id: Any,
        hint: str | None = None,
    ) -> None:
        self.report = report
        self.source_id = source_id
        super().__init__(message, hint=hint)


class MFANotConfiguredError(AuthSetupError):
    """A person has a confirmed second factor, but this `Auth` has no MFA to
    check the code: the login is refused (it never goes through with the
    password alone)."""

    beanie_code = "mfa_not_configured"


class RecoveryCodesConflictError(AuthRefusedError):
    """Another request is making new recovery codes for the same person: this
    one is refused, and the person has exactly one set."""

    beanie_code = "recovery_codes_conflict"
    status = 409
    public_text = "new recovery codes are being made"


class JWKSUnavailableError(AuthServiceUnavailableError):
    """The keys of the provider cannot be had. Fail closed."""

    beanie_code = "jwks_unavailable"


class _ProviderFetchError(ExternalError):
    """
    A fetch from a provider failed (`beanie.auth._provider_fetch`). `message`
    finishes a sentence whose subject the caller writes ("answered with HTTP
    503", "is too big", "took too long", "is not JSON", "is not an object").
    `error_body` is the start of the body of an answer that was not 200
    (empty for any other failure). Each caller turns it into the error of
    its own kind; it never reaches a user.
    """

    def __init__(
        self,
        message: str,
        *,
        hint: str,
        error_body: bytes = b"",
    ) -> None:
        super().__init__(message, hint=hint)
        self.error_body = error_body


class OAuthSetupError(AuthSetupError):
    """A wrong argument or setup of a provider, a service or a route."""

    beanie_code = "o_auth_setup"


class _OAuthReturnPathError(AuthExplainedRefusalError):
    """The requested return path cannot fit in the OAuth state cookie."""

    beanie_code = "oauth_return_path"
    status = 400


class OAuthError(AuthRefusedError):
    """
    A login with a provider failed. `beanie_code` is one of `cancelled`,
    `session_expired`, `provider_error`, `access_denied`. `reason` says why,
    for the log; `hint` tells the operator what to check (it is never sent to
    the browser). `status` is the answer to a token client for that code.
    """

    beanie_code = "o_auth"
    public_text = "the login with the provider failed"

    def __init__(
        self, code: str, reason: str = "", *, hint: str | None = None
    ) -> None:
        if code not in CODES:
            raise OAuthSetupError(
                f"the code must be one of {', '.join(CODES)}, not {code!r}",
                hint=f"Use one of {', '.join(CODES)} as the OAuthError code.",
            )
        self.reason = reason
        super().__init__(
            f"{code}: {reason}" if reason else code,
            code=code,
            hint=hint,
            status=OAUTH_STATUS[code],
        )


class UnknownProviderError(AuthRefusedError):
    """There is no provider with this name in the `Auth`."""

    beanie_code = "unknown_provider"
    status = 404
    public_text = "unknown provider"
    public_hint = "Use the name of a provider of this server."
    beanie_hint = "Name a provider that is in `Auth(authenticators=[...])`."


class UnknownPolicyError(AuthRefusedError):
    """A client asked for a login policy this route does not offer."""

    beanie_code = "unknown_policy"
    status = 400
    public_text = "unknown policy"
    public_hint = "Ask for one of the policies the server offers."

    def __init__(
        self, message: str = "the policy is not offered here"
    ) -> None:
        super().__init__(
            message, hint="Leave out `policy` or name one the route allows."
        )


class NoSecondStepError(AuthRefusedError):
    """The second step of a login was asked for, and this `Auth` has none."""

    beanie_code = "no_second_step"
    status = 404
    public_text = "no second step here"
    public_hint = "Log in with the password only."

    def __init__(
        self, message: str = "this Auth has no second factor"
    ) -> None:
        super().__init__(
            message, hint="Give `Auth` an `MFA` to have a second step."
        )


class AccountNotLinkedError(AuthRefusedError):
    """A person asked to unlink an account of a provider that is not linked."""

    beanie_code = "account_not_linked"
    status = 404
    public_text = "this account is not linked"
    public_hint = "Check the accounts that are linked first."

    def __init__(
        self, message: str = "the person has no account of this provider"
    ) -> None:
        super().__init__(
            message, hint="List the linked accounts before you unlink one."
        )


class NotAllowedError(AuthRefusedError):
    """The person is known and the rights do not allow this. `status` is 403
    unless the guard was given another."""

    beanie_code = "not_allowed"
    status = 403
    public_text = "not allowed"
    public_hint = "Ask for the right, or sign in as a person who has it."

    def __init__(
        self,
        status: int = 403,
        message: str = "the person has not the right for this",
    ) -> None:
        super().__init__(
            message,
            hint="Give the role of the person the right it needs.",
            status=status,
        )


class UnauthenticatedError(AuthRefusedError):
    """Nobody is signed in, or the proof was not accepted. The answer is a 401
    and carries the `challenge` (the `WWW-Authenticate` value) when there is
    one."""

    beanie_code = "unauthenticated"
    status = 401
    public_text = "Not authenticated"
    public_hint = "Sign in, then send the credential the challenge names."

    def __init__(
        self,
        challenge: str | None = None,
        message: str = "nobody is signed in",
    ) -> None:
        super().__init__(
            message, hint="Send a valid credential with the request."
        )
        self.challenge = challenge

    def response_headers(self) -> dict[str, str]:
        if self.challenge is None:
            return {}
        return {"WWW-Authenticate": self.challenge}


class BadCredentialsError(UnauthenticatedError):
    """The identifier or the password of a login is wrong. The answer is the
    same for a wrong password and for a person who does not exist."""

    beanie_code = "bad_credentials"
    public_text = "wrong identifier or password"
    public_hint = "Check the identifier and the password, then try again."

    def __init__(self, challenge: str | None = None) -> None:
        super().__init__(
            challenge, message="the identifier or the password is wrong"
        )


class BadSecondStepError(UnauthenticatedError):
    """The second step of a login was refused: a wrong code, a pending login
    that is over, or a person who may no more sign in. It is a 401, while the
    first step that asks for the second factor is a 403."""

    beanie_code = "bad_second_step"
    public_text = "wrong code or the pending login is over"
    public_hint = "Log in again with the password, then send a new code."

    def __init__(self, challenge: str | None = None) -> None:
        super().__init__(
            challenge, message="the second step of the login was refused"
        )


class CSRFError(AuthExplainedRefusalError):
    """A change with a session cookie came without the right CSRF token."""

    beanie_code = "csrf"
    status = 403
    public_text = "the request was refused"
