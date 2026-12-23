from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict

from beanie._numbers import number_of
from beanie.auth._models import User
from beanie.auth._token_limit import TokenLimit
from beanie.exceptions import AuthSetupError

if TYPE_CHECKING:
    from beanie.auth._backends import Credential

UserT = TypeVar("UserT", bound=User)


class AuthResult(BaseModel, Generic[UserT]):
    """
    What a request gives: the user, the limit of the token that was used
    (None when nothing narrows the user, as with a session), the token or
    session row, and how the person logged in. A frozen pydantic model: it is
    built by name, an unknown key is an error.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    user: UserT
    limit: TokenLimit | None = None
    token: Any = None
    method: str = "unknown"
    # the name of the cookie that carried the credential, None when it came
    # in a header: the browser sends a cookie on its own, so a change that
    # came in one needs a CSRF token
    cookie: str | None = None
    # the credential was added on its own, not by a script of the app: a header
    # a gateway adds, HTTP Basic. A request of another site carries it too, so
    # the adapter can ask where a change comes from
    ambient: bool = False


class IdentifyReason(StrEnum):
    """Why `Auth.identify` found nobody."""

    NONE = "none"  # no credential was sent
    INVALID = "invalid"  # sent, unknown, wrong or revoked
    EXPIRED = "expired"  # sent, and its time is over
    THROTTLED = "throttled"  # a limit holds: see `retry_after`
    SECOND_FACTOR = (
        "second_factor"  # a password on every request is not enough
    )
    UNAVAILABLE = "unavailable"  # the provider of the keys does not answer


@dataclass(frozen=True, slots=True)
class Identified(Generic[UserT]):
    """
    The answer of `Auth.identify`: who sent the request, or why nobody was
    found. `principal` is set exactly when `reason` is None. `credential` is
    what the request carried (None only for `IdentifyReason.NONE`), and
    `retry_after` is the wait in seconds of a `THROTTLED` or `UNAVAILABLE`
    answer.
    """

    principal: AuthResult[UserT] | None
    reason: IdentifyReason | None
    credential: Credential | None
    retry_after: float | None

    def __post_init__(self) -> None:
        if self.reason is not None and not isinstance(
            self.reason, IdentifyReason
        ):
            raise self._wrong(
                f"reason {self.reason!r} is not an IdentifyReason",
                "Use a member of IdentifyReason, such as IdentifyReason.INVALID.",
            )
        if (self.principal is None) == (self.reason is None):
            raise self._wrong(
                "a principal and a reason cannot both be set, nor both be None",
                "Give the principal with reason None, or no principal with "
                "the reason why.",
            )
        if (self.reason is IdentifyReason.NONE) != (self.credential is None):
            if self.reason is IdentifyReason.NONE:
                raise self._wrong(
                    "IdentifyReason.NONE means nothing was sent, so there is "
                    "no credential",
                    "Pass credential None, or use another reason.",
                )
            raise self._wrong(
                "an answer other than NONE names the credential that was sent",
                "Pass the Credential the strategy was given.",
            )
        if self.reason is IdentifyReason.THROTTLED:
            if not self._is_positive_wait(self.retry_after):
                raise self._wrong(
                    "THROTTLED needs retry_after as a finite number of "
                    "seconds above zero",
                    "Pass the wait of the limit, for example error.wait.",
                )
        elif self.reason is IdentifyReason.UNAVAILABLE:
            if self.retry_after is not None and not self._is_positive_wait(
                self.retry_after
            ):
                raise self._wrong(
                    "UNAVAILABLE retry_after must be None or a finite number "
                    "of seconds above zero",
                    "Pass None or the wait in seconds, for example error.retry_after.",
                )
        elif self.retry_after is not None:
            raise self._wrong(
                "retry_after belongs to THROTTLED or UNAVAILABLE only",
                "Pass retry_after None for any other answer.",
            )

    @staticmethod
    def _is_positive_wait(wait: object) -> bool:
        return (
            isinstance(wait, int | float)
            and number_of(wait) is not None
            and wait > 0
        )

    @staticmethod
    def _wrong(message: str, hint: str) -> AuthSetupError:
        return AuthSetupError(f"Identified: {message}", hint=hint)
