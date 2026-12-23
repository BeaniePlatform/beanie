"""Validation of JWTConfig and signing key size limits."""

from datetime import timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from beanie.auth import JWTConfig
from beanie.auth.keys import KeyRing, SigningKey
from beanie.exceptions import JWTSetupError

pytestmark = pytest.mark.unit

ISSUER = "https://api.example.com"
SECRET = "a-secret-of-at-least-thirty-two-bytes!"


@pytest.mark.parametrize("field", ["issuer", "audience"])
@pytest.mark.parametrize("invalid", ["", None, 17, b"api"])
def test_jwt_config_requires_nonempty_text(
    field: str, invalid: object
) -> None:
    values: dict[str, Any] = {"issuer": ISSUER, "audience": "api"}
    values[field] = invalid

    with pytest.raises(JWTSetupError) as caught:
        JWTConfig(secret=b"x" * 32, **values)

    assert caught.value.message == f"the JWT {field} must be non-empty text"
    assert caught.value.beanie_hint == (
        "For example, set issuer='https://api.example.com' and audience='api'."
    )

    config = JWTConfig(
        secret=b"x" * 32, issuer="local issuer", audience=" api v1 "
    )
    assert (config.issuer, config.audience) == ("local issuer", " api v1 ")


def test_jwt_secret_must_be_at_least_thirty_two_bytes() -> None:
    with pytest.raises(JWTSetupError, match="32") as caught:
        JWTConfig(secret="too short", issuer=ISSUER, audience="api")
    assert "at least 32 bytes" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "32" in caught.value.beanie_hint


def test_jwt_config_requires_secret_or_keys_exclusively() -> None:
    ring = KeyRing(SigningKey.generate(kid="k1"))
    with pytest.raises(JWTSetupError, match="secret or keys") as both:
        JWTConfig(secret=SECRET, keys=ring, issuer=ISSUER, audience="api")
    assert "either a secret or keys" in str(both.value)
    assert both.value.beanie_hint is not None
    assert "secret" in both.value.beanie_hint
    with pytest.raises(JWTSetupError, match="secret or keys") as neither:
        JWTConfig(issuer=ISSUER, audience="api")
    assert "either a secret or keys" in str(neither.value)
    assert neither.value.beanie_hint is not None
    assert "keys" in neither.value.beanie_hint


@pytest.mark.parametrize(
    "bad",
    [timedelta(hours=1), timedelta(minutes=6), timedelta(seconds=-1)],
)
def test_jwt_leeway_is_bounded_to_five_minutes(bad: timedelta) -> None:
    ring = KeyRing(SigningKey.generate(kid="k1"))
    with pytest.raises(JWTSetupError, match="leeway") as caught:
        JWTConfig(keys=ring, issuer=ISSUER, audience="api", leeway=bad)
    assert "0 to 5 minutes" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "timedelta" in caught.value.beanie_hint
    ok = JWTConfig(
        keys=ring,
        issuer=ISSUER,
        audience="api",
        leeway=timedelta(minutes=5),
    )
    assert ok.leeway == timedelta(minutes=5)


def test_signing_key_refuses_rsa_key_over_8192_bits() -> None:
    modulus = (1 << 9000) + 1
    public = rsa.RSAPublicNumbers(65537, modulus).public_key()
    pem = public.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with pytest.raises(JWTSetupError, match="8192") as caught:
        SigningKey.from_pem(pem, kid="big")
    assert "more than 8192 bits" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "8192" in caught.value.beanie_hint
