"""Signing keys and the key ring: ES256 by default, Ed25519, RS256, kid, and JWKS."""

from copy import deepcopy
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc.jwk import ECKey, OKPKey, RSAKey

from beanie.auth.keys import ALGORITHMS, KeyRing, SigningKey
from beanie.exceptions import JWTSetupError

pytestmark = pytest.mark.unit

PRIVATE_MEMBERS = {"d", "p", "q", "dp", "dq", "qi"}


def test_the_default_algorithm_is_es256() -> None:
    key = SigningKey.generate(kid="k1")
    assert key.alg == "ES256"
    assert key.can_sign is True


@pytest.mark.parametrize("alg", ["ES256", "Ed25519", "RS256"])
def test_every_algorithm_makes_a_key(alg: str) -> None:
    key = SigningKey.generate(alg, kid="k1")
    assert key.alg == alg
    assert key.kid == "k1"


def test_the_algorithms_are_fixed() -> None:
    assert set(ALGORITHMS) == {"ES256", "Ed25519", "RS256"}
    for bad in ("HS256", "none", "ES384", "PS256", "EdDSA", ""):
        with pytest.raises(JWTSetupError, match="algorithm"):
            SigningKey.generate(bad, kid="k1")


@pytest.mark.parametrize("bad", ["", "a b", "x" * 65, "ключ", "a/b", "a\n"])
def test_a_bad_kid_is_refused(bad: str) -> None:
    with pytest.raises(JWTSetupError, match="kid"):
        SigningKey.generate(kid=bad)


@pytest.mark.parametrize("alg", ["ES256", "Ed25519", "RS256"])
def test_a_key_round_trips_through_pem(alg: str) -> None:
    key = SigningKey.generate(alg, kid="k1")
    again = SigningKey.from_pem(key.to_pem(), kid="k1")
    assert again.alg == alg
    assert again.public_jwk() == key.public_jwk()
    assert again.can_sign is True


def test_the_algorithm_is_found_from_the_pem() -> None:
    ec = ECKey.generate_key("P-256").as_pem(private=True)
    ed = OKPKey.generate_key("Ed25519").as_pem(private=True)
    rsa_pem = RSAKey.generate_key(2048).as_pem(private=True)
    assert SigningKey.from_pem(ec, kid="a").alg == "ES256"
    assert SigningKey.from_pem(ed, kid="b").alg == "Ed25519"
    assert SigningKey.from_pem(rsa_pem, kid="c").alg == "RS256"


def test_a_given_algorithm_must_fit_the_key() -> None:
    ec = ECKey.generate_key("P-256").as_pem(private=True)
    with pytest.raises(JWTSetupError, match="algorithm"):
        SigningKey.from_pem(ec, kid="a", alg="RS256")


def test_signing_key_rejects_mismatched_algorithm() -> None:
    rsa_key = RSAKey.generate_key(2048, private=False)

    with pytest.raises(JWTSetupError, match=r"ES256.*RS256") as caught:
        SigningKey(rsa_key, kid="rsa", alg="ES256")

    assert caught.value.beanie_hint == "Use alg='RS256' with this key."


def test_signing_key_rejects_an_object_that_is_not_a_key() -> None:
    with pytest.raises(JWTSetupError, match="joserfc key") as caught:
        SigningKey(cast("Any", object()), kid="a", alg="ES256")

    assert "SigningKey.from_pem" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "metadata",
    [
        {"alg": "ES384"},
        {"use": "enc"},
        {"key_ops": ["sign"]},
        {"key_ops": ["verify"]},
    ],
    ids=["other-algorithm", "encryption", "no-verify", "no-sign"],
)
def test_signing_key_refuses_metadata_that_conflicts_with_signing(
    metadata: dict[str, Any],
) -> None:
    key = ECKey.generate_key("P-256", metadata)

    with pytest.raises(JWTSetupError, match="metadata conflicts") as caught:
        SigningKey(key, kid="a", alg="ES256")

    assert caught.value.beanie_hint is not None
    assert "key operations" in caught.value.beanie_hint


def test_signing_key_keeps_compatible_metadata_apart_from_its_source() -> None:
    source = ECKey.generate_key("P-256", {"key_ops": ["sign", "verify"]})
    wrapper = SigningKey(source, kid="a", alg="ES256")

    source.as_dict(private=True)["key_ops"].append("encrypt")

    assert wrapper.public_jwk()["key_ops"] == ["sign", "verify"]


def test_signing_key_refuses_a_weak_rsa_key_given_directly() -> None:
    with pytest.warns(UserWarning, match="2048"):
        weak = RSAKey.generate_key(1024)

    with pytest.raises(JWTSetupError, match="2048"):
        SigningKey(weak, kid="w", alg="RS256")


def test_other_curves_are_refused() -> None:
    p384 = ECKey.generate_key("P-384").as_pem(private=True)
    with pytest.raises(JWTSetupError, match="P-256"):
        SigningKey.from_pem(p384, kid="a")


def test_a_small_rsa_key_is_refused() -> None:
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    small = weak.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(JWTSetupError, match="2048"):
        SigningKey.from_pem(small, kid="a")


def test_other_ed_curves_are_refused() -> None:
    ed448 = OKPKey.generate_key("Ed448").as_pem(private=True)
    with pytest.raises(JWTSetupError, match="Ed25519"):
        SigningKey.from_pem(ed448, kid="a")


def test_not_a_key_is_refused() -> None:
    for bad in (
        "",
        "hello",
        "-----BEGIN PRIVATE KEY-----\nxx\n-----END PRIVATE KEY-----",
    ):
        with pytest.raises(JWTSetupError, match="key"):
            SigningKey.from_pem(bad, kid="a")


def test_a_public_pem_gives_a_verify_only_key() -> None:
    key = SigningKey.generate(kid="k1")
    public = SigningKey.from_pem(key.to_pem(private=False), kid="k1")
    assert public.can_sign is False
    assert public.public_jwk() == key.public_jwk()


def test_sign_false_drops_the_private_part() -> None:
    key = SigningKey.generate(kid="k1")
    only = SigningKey.from_pem(key.to_pem(), kid="k1", sign=False)
    assert only.can_sign is False
    with pytest.raises(JWTSetupError, match="private"):
        only.to_pem()


def test_the_public_jwk_has_no_private_members() -> None:
    for alg in ALGORITHMS:
        jwk = SigningKey.generate(alg, kid="k1").public_jwk()
        assert not PRIVATE_MEMBERS & set(jwk)
        assert jwk["kid"] == "k1"
        assert jwk["alg"] == alg
        assert jwk["use"] == "sig"


def test_wrappers_own_the_metadata_of_a_shared_jose_key() -> None:
    source = ECKey.generate_key(
        "P-256",
        {"kid": "source", "use": "sig", "key_ops": ["verify"]},
        private=False,
    )
    original = deepcopy(source.as_dict())

    first = SigningKey(source, kid="first", alg="ES256")
    second = SigningKey(source, kid="second", alg="ES256")

    assert first.public_jwk() == {**original, "kid": "first", "alg": "ES256"}
    assert second.public_jwk() == {**original, "kid": "second", "alg": "ES256"}
    assert source.as_dict() == original
    assert first.key is not source
    assert second.key is not source
    assert first.key is not second.key


def test_public_jwk_is_a_snapshot_of_nested_metadata() -> None:
    source = ECKey.generate_key(
        "P-256", {"key_ops": ["verify"]}, private=False
    )
    key = SigningKey(source, kid="public", alg="ES256")
    ring = KeyRing(key)

    jwk = key.public_jwk()
    jwk["key_ops"].clear()

    assert ring.jwks()["keys"][0]["key_ops"] == ["verify"]


def test_a_key_designated_for_encryption_is_refused() -> None:
    source = ECKey.generate_key("P-256", {"use": "enc"}, private=False)

    with pytest.raises(JWTSetupError, match="key metadata") as caught:
        SigningKey(source, kid="key", alg="ES256")

    assert caught.value.beanie_hint == (
        "Use a JWK intended for signatures with a matching algorithm. "
        "Its key operations must permit verification and, for a private key, "
        "signing."
    )


def test_the_repr_has_no_key_material() -> None:
    key = SigningKey.generate(kid="k1")
    text = repr(key)
    assert "k1" in text
    assert key.public_jwk()["x"] not in text
    assert "PRIVATE" not in text


def test_the_first_key_that_can_sign_signs() -> None:
    old = SigningKey.generate(kid="old")
    new = SigningKey.generate(kid="new")
    ring = KeyRing(new, old)
    assert ring.require_signing_key().kid == "new"
    assert [k.kid for k in ring.keys] == ["new", "old"]


def test_a_verify_only_key_never_signs() -> None:
    new = SigningKey.generate(kid="new")
    old = SigningKey.from_pem(new.to_pem(), kid="old", sign=False)
    assert KeyRing(old, new).require_signing_key().kid == "new"


def test_the_signing_key_can_be_named() -> None:
    a = SigningKey.generate(kid="a")
    b = SigningKey.generate(kid="b")
    assert KeyRing(a, b, signing="b").require_signing_key().kid == "b"


def test_a_named_signing_key_must_exist_and_be_able_to_sign() -> None:
    a = SigningKey.generate(kid="a")
    public = SigningKey.from_pem(a.to_pem(private=False), kid="p")
    with pytest.raises(JWTSetupError, match="signing"):
        KeyRing(a, signing="zzz")
    with pytest.raises(JWTSetupError, match="signing"):
        KeyRing(a, public, signing="p")


def test_a_ring_of_public_keys_cannot_sign() -> None:
    public = SigningKey.from_pem(
        SigningKey.generate(kid="p").to_pem(private=False), kid="p"
    )
    ring = KeyRing(public)
    with pytest.raises(JWTSetupError, match="signing"):
        ring.require_signing_key()


def test_signing_key_is_none_when_nothing_can_sign() -> None:
    public = SigningKey.from_pem(
        SigningKey.generate(kid="p").to_pem(private=False), kid="p"
    )
    assert KeyRing(public).signing_key is None
    assert KeyRing(SigningKey.generate(kid="a")).signing_key is not None


def test_a_ring_needs_a_key() -> None:
    with pytest.raises(JWTSetupError, match="at least one"):
        KeyRing()


def test_two_keys_cannot_share_a_kid() -> None:
    with pytest.raises(JWTSetupError, match="kid"):
        KeyRing(SigningKey.generate(kid="a"), SigningKey.generate(kid="a"))


def test_find_returns_a_key_by_kid_and_never_guesses() -> None:
    a = SigningKey.generate(kid="a")
    ring = KeyRing(a, SigningKey.generate(kid="b"))
    assert ring.find("a") is a
    assert ring.find("nobody") is None
    assert ring.find("") is None


def test_the_jwks_lists_every_public_key() -> None:
    a = SigningKey.generate("ES256", kid="a")
    b = SigningKey.generate("Ed25519", kid="b")
    document = KeyRing(a, b).jwks()
    assert [k["kid"] for k in document["keys"]] == ["a", "b"]
    for jwk in document["keys"]:
        assert not PRIVATE_MEMBERS & set(jwk)
