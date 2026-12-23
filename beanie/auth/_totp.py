"""
The one time code of an authenticator app: HOTP (RFC 4226) and TOTP
(RFC 6238), and the checks around a code.

The algorithm is the one every app speaks (SHA-1, six digits, thirty seconds)
unless the caller asks for more. A code is accepted in a window of one step
before and after the current one, for the difference of two clocks, and a step
that was accepted once is never accepted again (the caller keeps the last
accepted step). Every step of the window is computed for every check, so the
time a check takes does not tell which step matched.

Nothing here stores anything, and nothing here is public: the names are
internal.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from urllib.parse import quote

from beanie.exceptions import AuthSetupError

ALGORITHMS = {
    "sha1": hashlib.sha1,
    "sha256": hashlib.sha256,
    "sha512": hashlib.sha512,
}
PERIOD = 30
DIGITS = 6
WINDOW = 1  # steps before and after the current one
SECRET_BYTES = 20  # 160 bits, the size RFC 4226 recommends


def hotp(
    secret: bytes,
    counter: int,
    *,
    digits: int = DIGITS,
    algorithm: str = "sha1",
) -> str:
    """The code of a counter (RFC 4226 section 5.3), as text of `digits` digits."""
    if algorithm not in ALGORITHMS:
        raise AuthSetupError(
            f"the hash {algorithm!r} is not one of {sorted(ALGORITHMS)}",
            hint="Use algorithm='sha1', 'sha256', or 'sha512'.",
        )
    if not 6 <= digits <= 8:
        raise AuthSetupError(
            "a code has six to eight digits",
            hint="Set digits to 6, 7, or 8.",
        )
    mac = hmac.new(
        secret, struct.pack(">Q", counter), ALGORITHMS[algorithm]
    ).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def step_of(moment: datetime, *, period: int = PERIOD) -> int:
    """The time step (RFC 6238 section 4.2) of a moment, which has a time
    zone: a moment without one would be read in the local time of the
    machine."""
    if moment.tzinfo is None:
        raise AuthSetupError(
            "the moment needs a time zone",
            hint="Pass a timezone-aware datetime, for example datetime.now(UTC).",
        )
    return int(moment.timestamp()) // period


def new_secret() -> str:
    """A new random secret, in base32 without padding (what an app reads)."""
    raw = secrets.token_bytes(SECRET_BYTES)
    return base64.b32encode(raw).decode().rstrip("=")


def _raw(secret: str) -> bytes:
    text = secret.strip().upper().replace(" ", "")
    try:
        return base64.b32decode(text + "=" * (-len(text) % 8))
    except (binascii.Error, ValueError) as error:
        raise AuthSetupError(
            "the secret is not base32 text",
            hint="Provide a valid base32-encoded TOTP secret (for example from new_secret()).",
        ) from error


def otpauth_uri(
    secret: str,
    account: str,
    issuer: str,
    *,
    digits: int = DIGITS,
    period: int = PERIOD,
    algorithm: str = "sha1",
) -> str:
    """
    The link an app reads from a QR code (the Key Uri Format of Google
    Authenticator). The names are escaped, so a name cannot add a parameter.
    """
    if algorithm not in ALGORITHMS:
        raise AuthSetupError(
            f"the hash {algorithm!r} is not one of {sorted(ALGORITHMS)}",
            hint="Use algorithm='sha1', 'sha256', or 'sha512'.",
        )
    label = f"{quote(issuer, safe='')}:{quote(account, safe='')}"
    parameters = (
        f"secret={quote(secret, safe='')}"
        f"&issuer={quote(issuer, safe='')}"
        f"&algorithm={algorithm.upper()}"
        f"&digits={digits}"
        f"&period={period}"
    )
    return f"otpauth://totp/{label}?{parameters}"


def _normal(typed: object, digits: int) -> str | None:
    """The six digits a person typed, or None: spaces and dashes are ignored,
    anything else that is not an ASCII digit is refused."""
    if not isinstance(typed, str):
        return None
    text = typed.replace(" ", "").replace("-", "")
    if len(text) != digits or not (text.isascii() and text.isdigit()):
        return None
    return text


def check(
    secret: str,
    typed: object,
    now: datetime,
    *,
    window: int = WINDOW,
    last_step: int | None = None,
    digits: int = DIGITS,
    period: int = PERIOD,
    algorithm: str = "sha1",
) -> int | None:
    """
    The step that `typed` is the code of, or None. A step at or before
    `last_step` (one already used) is never accepted.
    """
    code = _normal(typed, digits)
    if code is None:
        return None
    raw = _raw(secret)
    current = step_of(now, period=period)
    found: int | None = None
    for step in range(current - window, current + window + 1):
        expected = hotp(raw, step, digits=digits, algorithm=algorithm)
        # every step is computed and compared, whatever matched before
        if hmac.compare_digest(expected.encode(), code.encode()):
            if last_step is None or step > last_step:
                found = step if found is None else max(found, step)
    return found
