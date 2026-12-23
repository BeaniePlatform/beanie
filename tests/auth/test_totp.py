"""RFC 4226 HOTP and RFC 6238 TOTP algorithm, secret, URI, and check rules."""

import base64
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from beanie.auth import _totp
from beanie.exceptions import AuthSetupError

pytestmark = pytest.mark.unit

RFC_SECRET = (
    b"12345678901234567890"  # RFC 4226 appendix D, RFC 6238 appendix B
)
RFC_SECRET_SHA256 = b"12345678901234567890123456789012"
RFC_SECRET_SHA512 = (
    b"1234567890123456789012345678901234567890123456789012345678901234"
)


def b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=")


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=UTC)


SECRET = b32(RFC_SECRET)


def code_for(seconds: int, **options: Any) -> str:
    return _totp.hotp(
        RFC_SECRET, _totp.step_of(at(seconds), period=30), digits=6, **options
    )


@pytest.mark.parametrize(
    "counter, expected",
    [
        (0, "755224"),
        (1, "287082"),
        (2, "359152"),
        (3, "969429"),
        (4, "338314"),
        (5, "254676"),
        (6, "287922"),
        (7, "162583"),
        (8, "399871"),
        (9, "520489"),
    ],
)
def test_hotp_matches_rfc_4226_vectors(counter: int, expected: str) -> None:
    assert _totp.hotp(RFC_SECRET, counter, digits=6) == expected


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_sha1_matches_rfc_6238_vectors(
    seconds: int, expected: str
) -> None:
    step = _totp.step_of(at(seconds), period=30)
    assert _totp.hotp(RFC_SECRET, step, digits=8) == expected


@pytest.mark.parametrize(
    "algorithm, secret, expected",
    [
        ("sha256", RFC_SECRET_SHA256, "46119246"),
        ("sha512", RFC_SECRET_SHA512, "90693936"),
    ],
)
def test_totp_sha256_and_sha512_match_rfc_6238_vectors(
    algorithm: str, secret: bytes, expected: str
) -> None:
    step = _totp.step_of(at(59), period=30)
    assert _totp.hotp(secret, step, digits=8, algorithm=algorithm) == expected


def test_unknown_hash_algorithm_is_refused() -> None:
    with pytest.raises(AuthSetupError, match="md5"):
        _totp.hotp(RFC_SECRET, 0, digits=6, algorithm="md5")


@pytest.mark.parametrize("digits", [5, 9, 0, -1])
def test_digit_count_outside_six_to_eight_is_refused(digits: int) -> None:
    with pytest.raises(AuthSetupError, match="digits"):
        _totp.hotp(RFC_SECRET, 0, digits=digits)


def test_new_secret_is_160_random_bits_in_base32() -> None:
    first, second = _totp.new_secret(), _totp.new_secret()
    assert first != second
    assert len(first) == 32
    assert set(first) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    assert len(base64.b32decode(first)) == 20


def test_otpauth_uri_names_issuer_and_account() -> None:
    uri = _totp.otpauth_uri("JBSWY3DPEHPK3PXP", "ann@example.com", "Acme Corp")
    assert uri.startswith("otpauth://totp/Acme%20Corp:ann%40example.com?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri
    assert "issuer=Acme%20Corp" in uri
    assert "algorithm=SHA1" in uri
    assert "digits=6" in uri
    assert "period=30" in uri


def test_otpauth_uri_escapes_special_characters() -> None:
    uri = _totp.otpauth_uri("JBSWY3DPEHPK3PXP", "a:b&c=d@x", "Evil&secret=X")
    assert uri.count("secret=") == 1
    assert "&secret=X" not in uri


def test_otpauth_uri_refuses_unknown_hash() -> None:
    with pytest.raises(AuthSetupError, match="md5"):
        _totp.otpauth_uri("JBSWY3DPEHPK3PXP", "a", "b", algorithm="md5")


def test_current_step_code_is_accepted() -> None:
    now = 1_700_000_000
    step = _totp.check(SECRET, code_for(now), at(now))
    assert step == _totp.step_of(at(now), period=30)


def test_adjacent_steps_are_accepted_for_clock_skew() -> None:
    now = 1_700_000_000
    assert _totp.check(SECRET, code_for(now - 30), at(now)) is not None
    assert _totp.check(SECRET, code_for(now + 30), at(now)) is not None


def test_two_steps_away_are_refused() -> None:
    now = 1_700_000_000
    assert _totp.check(SECRET, code_for(now - 90), at(now)) is None
    assert _totp.check(SECRET, code_for(now + 90), at(now)) is None


def test_window_can_be_narrowed_to_current_step() -> None:
    now = 1_700_000_000
    assert _totp.check(SECRET, code_for(now - 30), at(now), window=0) is None
    assert _totp.check(SECRET, code_for(now), at(now), window=0) is not None


def test_wrong_code_is_refused() -> None:
    now = 1_700_000_000
    right = code_for(now)
    wrong = f"{(int(right) + 1) % 1_000_000:06d}"
    assert _totp.check(SECRET, wrong, at(now)) is None


def test_used_step_is_not_accepted_again() -> None:
    now = 1_700_000_000
    step = _totp.check(SECRET, code_for(now), at(now))
    assert step is not None
    assert _totp.check(SECRET, code_for(now), at(now), last_step=step) is None


def test_older_step_is_refused_after_newer_step_used() -> None:
    now = 1_700_000_000
    newer = _totp.step_of(at(now + 30), period=30)
    assert (
        _totp.check(SECRET, code_for(now - 30), at(now), last_step=newer)
        is None
    )


def test_newer_step_is_accepted_after_older_step_used() -> None:
    now = 1_700_000_000
    older = _totp.step_of(at(now - 30), period=30)
    assert (
        _totp.check(SECRET, code_for(now + 30), at(now), last_step=older)
        is not None
    )


@pytest.mark.parametrize(
    "typed", ["", " ", "12345", "1234567", "abcdef", "12 34 5", "١٢٣٤٥٦"]
)
def test_non_six_ascii_digits_are_refused(typed: str) -> None:
    now = 1_700_000_000
    assert _totp.check(SECRET, typed, at(now)) is None


def test_spaces_and_dashes_in_code_are_ignored() -> None:
    now = 1_700_000_000
    code = code_for(now)
    assert _totp.check(SECRET, f"{code[:3]} {code[3:]}", at(now)) is not None
    assert _totp.check(SECRET, f"{code[:3]}-{code[3:]}", at(now)) is not None


@pytest.mark.parametrize("typed", [123456, None, b"123456", ["123456"]])
def test_non_text_code_is_refused(typed: Any) -> None:
    assert _totp.check(SECRET, typed, at(1_700_000_000)) is None


def test_non_base32_secret_is_refused() -> None:
    with pytest.raises(AuthSetupError, match="base32"):
        _totp.check("not base32 !!", "123456", at(1_700_000_000))


def test_naive_datetime_is_refused() -> None:
    naive = datetime(2026, 1, 1, 12, 0, 0)
    with pytest.raises(AuthSetupError, match="time zone"):
        _totp.step_of(naive)
    with pytest.raises(AuthSetupError, match="time zone"):
        _totp.check("JBSWY3DPEHPK3PXP", "123456", naive)


def test_aware_datetime_in_another_zone_is_same_step() -> None:
    utc = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    other = utc.astimezone(timezone(timedelta(hours=5)))
    assert _totp.step_of(utc) == _totp.step_of(other)
