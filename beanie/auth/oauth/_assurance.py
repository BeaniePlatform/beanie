"""
How strongly the provider proved the person.

With single sign-on the second factor is done at the provider, and its
id_token says what was done: `amr` (the methods, RFC 8176) and `auth_time`
(when the person last proved themselves, OpenID Connect Core section 2). This
module reads those claims of a token that was already verified and says
whether they are enough for what the operator asked, in one object:

    OIDC(..., assurance=Assurance(factors=2, max_age=timedelta(minutes=15)))

What counts is what the token says, not what was asked of the provider.
Everything fails closed: a claim that is missing, of a wrong type or not in
the shape of the standard counts as not proving anything. New fields (the
level `acr`) are added to this same object later.
"""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, model_validator

from beanie._numbers import number_of
from beanie.auth._amr import factors as amr_factors
from beanie.exceptions import OAuthSetupError

LEEWAY: Final = 60  # seconds of difference between two clocks


def _check_factors(factors: Any) -> None:
    if (
        isinstance(factors, bool)
        or not isinstance(factors, int)
        or not 0 <= factors <= 2
    ):
        raise OAuthSetupError(
            "Assurance(factors=...) is 0, 1 or 2: the kinds of proof "
            "the provider must show",
            hint="Set factors to 0, 1, or 2.",
        )


def _check_max_age(max_age: Any) -> None:
    if max_age is not None and (
        not isinstance(max_age, timedelta) or max_age < timedelta(0)
    ):
        raise OAuthSetupError(
            "Assurance(max_age=...) is a timedelta of 0 or more, for "
            "example timedelta(minutes=15)",
            hint="Pass a non-negative timedelta for max_age, or None.",
        )


class Assurance(BaseModel):
    """What a login with a provider must have shown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    factors: int = 0  # `amr` shows at least this many kinds of proof (0 to 2)
    max_age: timedelta | None = None  # time since `auth_time`

    def __init__(self, **data: Any) -> None:
        if "factors" in data:
            _check_factors(data["factors"])
        if "max_age" in data:
            _check_max_age(data["max_age"])
        super().__init__(**data)

    @model_validator(mode="after")
    def _check_assurance(self) -> Assurance:
        _check_factors(self.factors)
        _check_max_age(self.max_age)
        return self


def check(claims: dict[str, Any], rule: Assurance, now: float) -> str | None:
    """The reason the login is refused, or None when it shows enough."""
    if rule.factors and amr_factors(claims.get("amr")) < rule.factors:
        return f"the provider did not show {rule.factors} factors (amr)"
    if rule.max_age is not None:
        proved = number_of(claims.get("auth_time"))
        if proved is None:
            return "the token has no auth_time, so the age of the login is unknown"
        if proved > now + LEEWAY:
            return "the auth_time is in the future"
        if now - proved > rule.max_age.total_seconds() + LEEWAY:
            return "the login is too old"
    return None


def request_params(rule: Assurance) -> dict[str, str]:
    """What to ask the provider (OpenID Connect Core section 3.1.2.1)."""
    asked: dict[str, str] = {}
    if rule.max_age is not None:
        asked["max_age"] = str(math.ceil(rule.max_age.total_seconds()))
    return asked
