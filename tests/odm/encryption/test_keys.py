"""Keys(root=...) validation and HKDF key derivation isolation."""

import copy
import json
import pickle
import secrets

import pytest
from pydantic import ValidationError

from beanie._encryption import derive, seal, unseal
from beanie.fields import (
    AesGcm256,
    AesGcmSiv,
    AesSiv,
    ChaCha20Poly1305,
    Keys,
)
from tests.ci.optional_imports import raised

pytestmark = [pytest.mark.unit, pytest.mark.crypto]

ROOT = b"ROOT-SECRET-0123456789ABCDEFGHIJ"  # 32 bytes
ALGORITHMS = [AesGcm256(), ChaCha20Poly1305(), AesGcmSiv(), AesSiv()]
KNOWN = {
    "gcm": "699c6fa04f34c5dc6c40be58c4f8cc2e58f177076797921a113a570ea771a0a0",
    "siv": (
        "c449e7ee0c41789e59d627f94a04bd43d8f075f2c7101a89618ddb282a2d2514"
        "bd40c978a4927ab6e174f832298f2f300c62cb2a6a7d8201acd6f1a72cdaa29d"
    ),
}


def test_the_root_is_bytes_of_at_least_32():
    assert len(ROOT) == 32
    Keys(root=ROOT)
    Keys(root=secrets.token_bytes(64))
    for bad in (b"", b"x" * 31):
        with pytest.raises(ValidationError) as caught:
            Keys(root=bad)
        assert "secrets.token_bytes(32)" in str(caught.value)


@pytest.mark.parametrize("bad", ["a" * 40, bytearray(ROOT), 5, None, [1]])
def test_a_text_or_a_non_bytes_is_not_a_root(bad):
    with pytest.raises(ValidationError):
        Keys(root=bad)


def test_the_root_is_in_no_text_of_the_object_or_of_an_error():
    keys = Keys(root=ROOT)
    shown = [
        repr(keys),
        str(keys),
        str(keys.model_dump()),
        keys.model_dump_json(),
        repr(keys.root),
    ]
    for text in shown:
        assert "ROOT-SECRET" not in text
    short = b"ROOT-SHORT"
    with pytest.raises(ValidationError) as caught:
        Keys(root=short)
    assert "ROOT-SHORT" not in str(caught.value)
    assert "ROOT-SHORT" not in repr(caught.value.errors(include_input=False))


def test_the_keys_are_frozen_and_can_be_copied():
    keys = Keys(root=ROOT)
    with pytest.raises(ValidationError):
        keys.root = b"y" * 32
    assert copy.deepcopy(keys) == keys
    assert pickle.loads(pickle.dumps(keys)) == keys
    assert json.loads(keys.model_dump_json())


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_a_derived_key_has_the_size_of_the_algorithm(algorithm):
    size = 64 if isinstance(algorithm, AesSiv) else 32
    assert len(derive(Keys(root=ROOT), algorithm, "Person.card")) == size


def test_a_derived_key_depends_on_everything_it_is_made_from():
    keys = Keys(root=ROOT)
    base = derive(keys, AesGcm256(), "Person.card")
    assert derive(keys, AesGcm256(), "Person.card") == base
    assert derive(keys, AesGcm256(), "Person.other") != base
    assert derive(keys, AesGcm256(), "Person.card", version=1) != base
    assert derive(keys, ChaCha20Poly1305(), "Person.card") != base
    assert derive(Keys(root=b"S" * 32), AesGcm256(), "Person.card") != base


def test_two_algorithms_of_one_name_share_no_part_of_the_key():
    keys = Keys(root=ROOT)
    gcm = derive(keys, AesGcm256(), "tokens")
    siv = derive(keys, AesSiv(), "tokens")
    assert siv[:32] != gcm
    assert siv[32:] != gcm


def test_the_derivation_is_pinned_by_a_known_answer():
    keys = Keys(root=ROOT)
    assert derive(keys, AesGcm256(), "Person.card").hex() == KNOWN["gcm"]
    assert (
        derive(keys, AesSiv(), "Person.card", version=2).hex() == KNOWN["siv"]
    )


def test_derived_keys_seal_and_open_every_algorithm():
    keys = Keys(root=ROOT)
    for algorithm in ALGORITHMS:
        key = derive(keys, algorithm, "Person.card")
        envelope = seal(algorithm, key, "Person.card", "Person.card", b"v")
        opened = unseal(
            envelope,
            lambda name, version, a=algorithm: derive(keys, a, name, version),
            "Person.card",
        )
        assert opened == b"v"


def test_a_key_name_with_a_dot_or_a_separator_cannot_collide():
    keys = Keys(root=ROOT)
    one = derive(keys, AesGcm256(), "a.b")
    two = derive(keys, AesGcm256(), "a")
    three = derive(keys, AesGcm256(), "a\x00b")
    assert len({one, two, three}) == 3


def test_a_missing_cryptography_names_the_extra():
    found = raised(
        {"cryptography"},
        """
        from beanie._encryption import derive
        from beanie.fields import AesGcm256, Keys
        derive(Keys(root=b"ROOT-SECRET-0123456789ABCDEFGHIJ"),
               AesGcm256(), "Person.card")
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "beanie[encryption]" in found["text"]
