"""
Password hashes: scrypt of our own, and the hashes of other systems, which
are verified and marked for a replacement at the next login.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from types import ModuleType

from beanie._b64 import b64url_decode, b64url_encode
from beanie._optional import install_command
from beanie.auth._wire_names import HashScheme
from beanie.exceptions import (
    AuthSetupError,
    UnsupportedHashError,
    WeakPasswordError,
)

OWN = HashScheme.SCRYPT
REAL_SCRYPT_N = 2**17  # 128 MB with r=8, about half a second
DEFAULT_SCRYPT_N = REAL_SCRYPT_N
_MAX_SCRYPT = (2**17, 16, 4)  # n, r, p that we accept from a stored hash
_MAX_PBKDF2_ROUNDS = 5_000_000
_SCRYPT_MEMORY = 256 * 1024 * 1024


def _needs(hash_kind: str, package: str) -> str:
    return (
        f"{hash_kind} needs the {package} package: "
        f"{install_command('auth-compat')}"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Verification:
    """The answer of `PasswordHasher.verify`."""

    ok: bool
    needs_rehash: bool = False


def _bcrypt() -> ModuleType | None:
    try:
        import bcrypt
    except ImportError:
        return None
    return bcrypt


# Ceilings for an imported argon2 hash: the stored cost is set by whoever
# wrote the hash, so it is capped before any work is done.
_ARGON2_MAX_TIME = 3
_ARGON2_MAX_MEMORY_KIB = 65536
_ARGON2_MAX_PARALLELISM = 4


def _argon2() -> ModuleType | None:
    try:
        import argon2
    except ImportError:
        return None
    return argon2


def _scrypt_problem(n: int, r: int, p: int) -> str | None:
    """Why scrypt of these parameters is refused, or None. One rule for the
    hasher and for the check of a stored hash, so a hash we write is a hash
    we can verify."""
    if n < 2 or n & (n - 1):
        return "n must be a power of two, 2 or more"
    if r < 1 or p < 1:
        return "r and p must be 1 or more"
    if n > _MAX_SCRYPT[0] or r > _MAX_SCRYPT[1] or p > _MAX_SCRYPT[2]:
        return (
            f"n is at most {_MAX_SCRYPT[0]}, r at most {_MAX_SCRYPT[1]} "
            f"and p at most {_MAX_SCRYPT[2]}"
        )
    if 128 * r * (n + p + 2) > _SCRYPT_MEMORY:
        return f"n and r need more than {_SCRYPT_MEMORY >> 20} MB of memory"
    return None


def _check_scrypt(n: int, r: int, p: int) -> None:
    problem = _scrypt_problem(n, r, p)
    if problem is not None:
        raise AuthSetupError(
            f"the scrypt parameters n={n}, r={r}, p={p} are refused: "
            f"{problem}. A hash with them could be written but never be "
            "verified.",
            hint="Choose valid scrypt parameters (power-of-two scrypt_n, positive scrypt_r and scrypt_p within memory limits).",
        )


class PasswordHasher:
    def __init__(
        self,
        *,
        min_length: int = 10,
        max_length: int = 1024,
        scrypt_n: int | None = None,
        scrypt_r: int = 8,
        scrypt_p: int = 1,
    ) -> None:
        self.min_length = min_length
        self.max_length = max_length
        self._params = (
            DEFAULT_SCRYPT_N if scrypt_n is None else scrypt_n,
            scrypt_r,
            scrypt_p,
        )
        _check_scrypt(*self._params)

    def check_policy(self, password: str) -> None:
        """Check the password policy and require valid UTF-8 text."""
        if not password.strip():
            raise WeakPasswordError(
                "a password must not be blank",
                hint="Choose a non-blank password.",
            )
        if len(password) < self.min_length:
            raise WeakPasswordError(
                f"a password must have at least {self.min_length} characters",
                hint=f"Choose a password with at least {self.min_length} characters.",
            )
        if len(password) > self.max_length:
            raise WeakPasswordError(
                f"a password must have at most {self.max_length} characters",
                hint=f"Choose a password with at most {self.max_length} characters.",
            )
        try:
            password.encode("utf-8")
        except UnicodeEncodeError:
            raise WeakPasswordError(
                "a password must be valid UTF-8 text",
                hint="Remove any unpaired Unicode surrogate characters.",
            ) from None

    def hash(self, password: str) -> str:
        n, r, p = self._params
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_SCRYPT_MEMORY,
        )
        return (
            f"{OWN}${n}${r}${p}${b64url_encode(salt)}${b64url_encode(digest)}"
        )

    def verify(self, password: str, stored: str) -> Verification:
        if stored.startswith(OWN + "$"):
            return self._verify_own(password, stored)
        if stored.startswith("pbkdf2_sha256$"):
            return self._verify_django(password, stored)
        if stored.startswith(("$2a$", "$2b$", "$2y$")):
            return self._verify_bcrypt(password, stored)
        if stored.startswith("$argon2"):
            return self._verify_argon2(password, stored)
        return Verification(ok=False)

    def import_problem(self, stored: str) -> str | None:
        """
        Why `verify` could never accept this stored hash, or None. Used by the
        import, so an account that could not sign in with its old password is
        refused with a reason and not imported. The text names the kind and
        the numbers, never the stored value.
        """
        if stored.startswith(OWN + "$"):
            try:
                _, n_text, r_text, p_text, _, _ = stored.split("$")
                problem = _scrypt_problem(
                    int(n_text), int(r_text), int(p_text)
                )
            except ValueError:
                return "the scrypt hash cannot be read"
            return None if problem is None else f"the scrypt hash: {problem}"
        if stored.startswith("pbkdf2_sha256$"):
            try:
                rounds = int(stored.split("$", 3)[1])
            except (ValueError, IndexError):
                return "the pbkdf2_sha256 hash cannot be read"
            if not 0 < rounds <= _MAX_PBKDF2_ROUNDS:
                return (
                    f"the pbkdf2_sha256 hash has {rounds} rounds, more than "
                    f"the {_MAX_PBKDF2_ROUNDS} that are accepted"
                )
            return None
        if stored.startswith(("$2a$", "$2b$", "$2y$")):
            if _bcrypt() is None:
                return _needs("a bcrypt hash", "bcrypt")
            return None
        if stored.startswith("$argon2"):
            argon2 = _argon2()
            if argon2 is None:
                return _needs("an argon2 hash", "argon2-cffi")
            try:
                found = argon2.extract_parameters(stored)
            except (argon2.exceptions.Argon2Error, ValueError):
                return "the argon2 hash cannot be read"
            over = [
                f"{name} {value} (at most {ceiling})"
                for name, value, ceiling in (
                    ("time cost", found.time_cost, _ARGON2_MAX_TIME),
                    (
                        "memory cost in KiB",
                        found.memory_cost,
                        _ARGON2_MAX_MEMORY_KIB,
                    ),
                    (
                        "parallelism",
                        found.parallelism,
                        _ARGON2_MAX_PARALLELISM,
                    ),
                )
                if value > ceiling
            ]
            if over:
                return (
                    "the argon2 hash asks for more work than is accepted: "
                    + ", ".join(over)
                )
            return None
        return "the hash is of a kind that cannot be verified"

    def _verify_own(self, password: str, stored: str) -> Verification:
        try:
            _, n_text, r_text, p_text, salt, digest = stored.split("$")
            n, r, p = int(n_text), int(r_text), int(p_text)
            if _scrypt_problem(n, r, p) is not None:
                return Verification(ok=False)
            expected = b64url_decode(digest)
            actual = hashlib.scrypt(
                password.encode(),
                salt=b64url_decode(salt),
                n=n,
                r=r,
                p=p,
                maxmem=_SCRYPT_MEMORY,
                dklen=len(expected),
            )
        except ValueError:
            return Verification(ok=False)
        if not hmac.compare_digest(actual, expected):
            return Verification(ok=False)
        return Verification(ok=True, needs_rehash=(n, r, p) != self._params)

    @staticmethod
    def _verify_django(password: str, stored: str) -> Verification:
        try:
            _, rounds_text, salt, encoded = stored.split("$", 3)
            rounds = int(rounds_text)
            if not 0 < rounds <= _MAX_PBKDF2_ROUNDS:
                return Verification(ok=False)
            digest = hashlib.pbkdf2_hmac(
                "sha256", password.encode(), salt.encode(), rounds
            )
        except ValueError:
            return Verification(ok=False)
        expected = base64.b64encode(digest).decode().strip()
        ok = hmac.compare_digest(expected.encode(), encoded.encode())
        return Verification(ok=ok, needs_rehash=ok)

    @staticmethod
    def _verify_bcrypt(password: str, stored: str) -> Verification:
        bcrypt = _bcrypt()
        if bcrypt is None:
            raise UnsupportedHashError(
                _needs("a bcrypt hash", "bcrypt"),
                hint="Install the bcrypt package to verify bcrypt password hashes.",
            )
        try:
            # bcrypt only reads the first 72 bytes
            ok = bcrypt.checkpw(password.encode()[:72], stored.encode())
        except ValueError:
            return Verification(ok=False)
        return Verification(ok=bool(ok), needs_rehash=bool(ok))

    @staticmethod
    def _verify_argon2(password: str, stored: str) -> Verification:
        argon2 = _argon2()
        if argon2 is None:
            raise UnsupportedHashError(
                _needs("an argon2 hash", "argon2-cffi"),
                hint="Install the argon2-cffi package to verify Argon2 password hashes.",
            )
        try:
            found = argon2.extract_parameters(stored)
            if (
                found.time_cost > _ARGON2_MAX_TIME
                or found.memory_cost > _ARGON2_MAX_MEMORY_KIB
                or found.parallelism > _ARGON2_MAX_PARALLELISM
            ):
                return Verification(ok=False)
            argon2.PasswordHasher().verify(stored, password)
        except (argon2.exceptions.Argon2Error, ValueError):
            return Verification(ok=False)
        return Verification(ok=True, needs_rehash=True)
