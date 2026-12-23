"""Password hashing, verification, policy checks, and foreign hash migration."""

import base64
import dataclasses
import hashlib

import pytest

from beanie.auth import PasswordHasher, Verification
from beanie.exceptions import (
    AuthSetupError,
    BeanieError,
    WeakPasswordError,
)
from tests.ci.optional_imports import raised

pytestmark = pytest.mark.unit

GOOD = "a long enough password"
FAST_N = 2**12


def test_the_default_cost_follows_current_guidance() -> None:
    hasher = PasswordHasher()
    stored = hasher.hash(GOOD)
    kind, n, r, p = stored.split("$")[:4]
    assert kind == "beanie_scrypt"
    assert (int(n), int(r), int(p)) == (2**17, 8, 1)
    assert hasher.verify(GOOD, stored).ok


def test_a_hash_of_the_old_default_is_replaced_at_login() -> None:
    old = PasswordHasher(scrypt_n=2**14).hash(GOOD)
    result = PasswordHasher().verify(GOOD, old)
    assert result.ok
    assert result.needs_rehash


def test_hash_has_the_parameters_inside() -> None:
    stored = PasswordHasher(scrypt_n=FAST_N).hash(GOOD)
    kind, n, r, p, salt, digest = stored.split("$")
    assert kind == "beanie_scrypt"
    assert (int(n), int(r), int(p)) == (FAST_N, 8, 1)
    assert salt
    assert digest


def test_same_password_gives_different_hashes() -> None:
    hasher = PasswordHasher(scrypt_n=FAST_N)
    assert hasher.hash(GOOD) != hasher.hash(GOOD)


def test_verify_right_and_wrong() -> None:
    hasher = PasswordHasher(scrypt_n=FAST_N)
    stored = hasher.hash(GOOD)
    assert hasher.verify(GOOD, stored).ok
    assert not hasher.verify("another password", stored).ok


def test_own_hash_with_current_parameters_needs_no_rehash() -> None:
    hasher = PasswordHasher(scrypt_n=FAST_N)
    assert hasher.verify(GOOD, hasher.hash(GOOD)).needs_rehash is False


def test_old_parameters_need_a_rehash() -> None:
    old = PasswordHasher(scrypt_n=2**8).hash(GOOD)
    result = PasswordHasher(scrypt_n=FAST_N).verify(GOOD, old)
    assert result.ok
    assert result.needs_rehash


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "garbage",
        "beanie_scrypt$x$8$1$AAAA$AAAA",
        "beanie_scrypt$16384$8$1$AAAA",
        "beanie_scrypt$16384$8$1$!!!$!!!",
    ],
)
def test_damaged_hashes_never_match(stored: str) -> None:
    result = PasswordHasher(scrypt_n=FAST_N).verify(GOOD, stored)
    assert not result.ok
    assert not result.needs_rehash


def test_policy_minimum_length() -> None:
    hasher = PasswordHasher(min_length=12)
    with pytest.raises(WeakPasswordError, match="12"):
        hasher.check_policy("short")
    hasher.check_policy("exactly 12 ch")


def test_policy_maximum_length_keeps_hashing_cheap() -> None:
    hasher = PasswordHasher(max_length=50)
    with pytest.raises(WeakPasswordError, match="50"):
        hasher.check_policy("x" * 51)


def test_policy_refuses_a_blank_password() -> None:
    with pytest.raises(WeakPasswordError, match="blank"):
        PasswordHasher(min_length=1).check_policy("   ")


@pytest.mark.parametrize("codepoint", [0xD800, 0xDFFF])
def test_policy_rejects_unencodable_text(codepoint: int) -> None:
    text = "sample text" + chr(codepoint)

    with pytest.raises(WeakPasswordError, match="UTF-8") as rejected:
        PasswordHasher().check_policy(text)

    assert "surrogate" in (rejected.value.beanie_hint or "")


def django_pbkdf2(
    password: str, salt: str = "saltsalt", rounds: int = 1000
) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), rounds
    )
    encoded = base64.b64encode(digest).decode().strip()
    return f"pbkdf2_sha256${rounds}${salt}${encoded}"


def test_django_pbkdf2_hash_is_verified_and_marked_for_rehash() -> None:
    stored = django_pbkdf2(GOOD)
    hasher = PasswordHasher(scrypt_n=FAST_N)
    result = hasher.verify(GOOD, stored)
    assert result.ok
    assert result.needs_rehash
    wrong = hasher.verify("wrong", stored)
    assert not wrong.ok
    assert not wrong.needs_rehash


def test_bcrypt_hash_is_verified_and_marked_for_rehash() -> None:
    bcrypt = pytest.importorskip("bcrypt")
    stored = bcrypt.hashpw(GOOD.encode(), bcrypt.gensalt(rounds=4)).decode()
    hasher = PasswordHasher(scrypt_n=FAST_N)
    result = hasher.verify(GOOD, stored)
    assert result.ok
    assert result.needs_rehash
    assert not hasher.verify("wrong", stored).ok


def test_argon2_hash_is_verified_and_marked_for_rehash() -> None:
    argon2 = pytest.importorskip("argon2")
    stored = argon2.PasswordHasher().hash(GOOD)
    hasher = PasswordHasher(scrypt_n=FAST_N)
    result = hasher.verify(GOOD, stored)
    assert result.ok
    assert result.needs_rehash
    assert not hasher.verify("wrong", stored).ok


@pytest.mark.parametrize(
    "profile",
    [
        {"time_cost": 4},
        {"memory_cost": 131072},
        {"parallelism": 8},
    ],
    ids=["iterations", "memory", "parallelism"],
)
def test_an_argon2_hash_above_the_import_ceiling_fails_verification(
    profile: dict[str, int],
) -> None:
    argon2 = pytest.importorskip("argon2")
    stored = argon2.PasswordHasher(**profile).hash(GOOD)
    result = PasswordHasher(scrypt_n=FAST_N).verify(GOOD, stored)
    assert not result.ok
    assert not result.needs_rehash


def test_an_argon2_hash_at_the_import_ceiling_is_verified() -> None:
    argon2 = pytest.importorskip("argon2")
    stored = argon2.PasswordHasher(
        time_cost=3, memory_cost=65536, parallelism=4
    ).hash(GOOD)
    assert PasswordHasher(scrypt_n=FAST_N).verify(GOOD, stored).ok


def test_an_argon2_hash_below_the_import_ceiling_is_verified() -> None:
    argon2 = pytest.importorskip("argon2")
    stored = argon2.PasswordHasher(
        time_cost=1, memory_cost=8192, parallelism=1
    ).hash(GOOD)
    assert PasswordHasher(scrypt_n=FAST_N).verify(GOOD, stored).ok


def test_a_hash_in_an_unknown_format_fails_ordinary_verification() -> None:
    result = PasswordHasher(scrypt_n=FAST_N).verify(
        GOOD, "legacy-example$sample-digest"
    )
    assert not result.ok
    assert not result.needs_rehash


BCRYPT = "$2b$04$abcdefghijklmnopqrstuv"
ARGON2 = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA"


@pytest.mark.parametrize(
    "library, stored, words",
    [
        (
            "bcrypt",
            BCRYPT,
            "a bcrypt hash needs the bcrypt package: "
            "pip install 'beanie[auth-compat]'",
        ),
        (
            "argon2",
            ARGON2,
            "an argon2 hash needs the argon2-cffi package: "
            "pip install 'beanie[auth-compat]'",
        ),
    ],
)
def test_a_foreign_format_without_its_package_says_what_to_install(
    library: str, stored: str, words: str
) -> None:
    found = raised(
        {library},
        f"""
        from beanie.auth import PasswordHasher
        hasher = PasswordHasher()
        assert hasher.import_problem({stored!r}) == {words!r}
        hasher.verify("a password", {stored!r})
        """,
    )
    assert found is not None
    assert found["kind"] == "UnsupportedHashError"
    assert found["text"] == words


@pytest.mark.parametrize(
    "options",
    [
        {"scrypt_p": 8},
        {"scrypt_n": 2**18, "scrypt_r": 4},
        {"scrypt_r": 17},
        {"scrypt_n": 2**17, "scrypt_r": 16},
        {"scrypt_n": 1000},
        {"scrypt_n": 1},
        {"scrypt_r": 0},
        {"scrypt_p": 0},
    ],
)
def test_parameters_that_verify_would_refuse_are_refused_at_once(
    options: dict[str, int],
) -> None:
    with pytest.raises(AuthSetupError, match="scrypt"):
        PasswordHasher(**options)


def test_the_largest_accepted_parameters_hash_and_verify() -> None:
    hasher = PasswordHasher(scrypt_n=2**15, scrypt_r=16, scrypt_p=4)
    assert hasher.verify(GOOD, hasher.hash(GOOD)).ok is True


def test_the_error_is_a_beanie_error() -> None:
    with pytest.raises(BeanieError):
        PasswordHasher(scrypt_p=8)


def test_a_stored_hash_with_non_ascii_text_is_a_failed_check_not_an_error() -> (
    None
):
    django = "pbkdf2_sha256$1000$salt$" + "é" * 10
    assert PasswordHasher(scrypt_n=FAST_N).verify(GOOD, django).ok is False


def test_a_verification_cannot_be_changed() -> None:
    answer = Verification(ok=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        answer.__setattr__("ok", False)
