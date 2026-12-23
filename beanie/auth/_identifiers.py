"""
What a person can log in with: an e-mail, a username, a phone, or a kind of
your own. A kind turns what was typed into one stored form and checks it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import ValidationError

from beanie.exceptions import IdentifierError

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_USERNAME = re.compile(r"[a-z0-9._-]+")
_PHONE = re.compile(r"\+[1-9][0-9]{7,14}")


MAX_RAW = 254


def canonical_name(text: str) -> str:
    """
    The folded form for usernames and general throttle keys: trimmed,
    NFKC, case-folded, NFKC again (the order the Unicode standard gives for
    caseless matching). The long s and the sharp s fold to s and ss, the
    full-width letters to the plain ones, so every spelling of one name is
    one name.
    """
    text = unicodedata.normalize("NFKC", text.strip()).casefold()
    return unicodedata.normalize("NFKC", text)


def _nothing(value: str) -> None:
    return None


@dataclass(frozen=True, slots=True)
class IdentifierKind:
    name: str
    normalize: Callable[[str], str] = field(default=str)
    validate: Callable[[str], object] = field(default=_nothing)
    # longest text taken, counted before the text is folded (254 is the
    # longest e-mail address)
    max_raw: int = MAX_RAW

    def prepare(self, raw: str) -> str:
        """The stored form of `raw`, or `IdentifierError`."""
        if not isinstance(raw, str):
            raise IdentifierError(
                f"a {self.name} must be text",
                hint=f"Pass a string value for {self.name}.",
            )
        if len(raw) > self.max_raw:
            raise IdentifierError(
                f"a {self.name} is too long",
                hint=f"Use a {self.name} of at most {self.max_raw} characters.",
            )
        try:
            value = self.normalize(raw.strip())
            if not value:
                raise IdentifierError(
                    f"a {self.name} must not be empty",
                    hint=f"Provide a non-empty {self.name}.",
                )
            self.validate(value)
        except ValidationError:
            # pydantic says its own error: it is not translated
            raise
        except ValueError as error:
            # the functions of a kind of your own are user code: what they
            # say is wrong with the text is an `IdentifierError`
            raise IdentifierError(
                str(error), hint=IdentifierError.public_hint
            ) from error
        return value


def _check_email(value: str) -> None:
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in value):
        raise IdentifierError(
            "an e-mail address contains a control or format character",
            hint="Remove the control or format character and try again.",
        )
    if len(value) > 254 or not _EMAIL.fullmatch(value):
        raise IdentifierError(
            "this is not an e-mail address",
            hint="Provide an e-mail address like user@example.com.",
        )


def _phone(value: str) -> str:
    return re.sub(r"[\s().-]", "", value)


def _check_phone(value: str) -> None:
    if not _PHONE.fullmatch(value):
        raise IdentifierError(
            "a phone number must be international, like +351912345678",
            hint="Start the phone number with '+' followed by the country code and digits.",
        )


class Identifiers:
    """The kinds that come with Beanie."""

    @staticmethod
    def email() -> IdentifierKind:
        return IdentifierKind("email", str.lower, _check_email)

    @staticmethod
    def username(
        *, min_length: int = 3, max_length: int = 64
    ) -> IdentifierKind:
        def check(value: str) -> None:
            if len(value) < min_length:
                raise IdentifierError(
                    f"a username must have at least {min_length} characters",
                    hint=f"Choose a username of at least {min_length} characters.",
                )
            if len(value) > max_length:
                raise IdentifierError(
                    f"a username must have at most {max_length} characters",
                    hint=f"Choose a username of at most {max_length} characters.",
                )
            if not _USERNAME.fullmatch(value):
                raise IdentifierError(
                    "a username has letters a to z, digits and . _ - only",
                    hint="Use only ASCII letters, digits, '.', '_', or '-' in the username.",
                )

        return IdentifierKind("username", canonical_name, check)

    @staticmethod
    def phone() -> IdentifierKind:
        return IdentifierKind("phone", _phone, _check_phone)
