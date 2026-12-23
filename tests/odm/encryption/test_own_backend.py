"""Contract tests for the own encryption backend across all four algorithms."""

import pytest

from beanie._encryption import (
    FORMAT,
    header_of,
    key_size,
    seal,
    unseal,
)
from beanie.exceptions import StoredDataError, UsageError
from beanie.fields import AesGcm256, AesGcmSiv, AesSiv, ChaCha20Poly1305
from tests.ci.optional_imports import raised

pytestmark = [pytest.mark.contract, pytest.mark.crypto]

ALGORITHMS = [AesGcm256(), ChaCha20Poly1305(), AesGcmSiv(), AesSiv()]
IDS = {"AesGcm256": 1, "ChaCha20Poly1305": 2, "AesGcmSiv": 3, "AesSiv": 4}
CONTEXT = "Person.card"
NAME = "Person.card"


def key_for(algorithm, fill=7):
    return bytes([fill]) * key_size(algorithm)


def lookup(algorithm, fill=7):
    keys = {(NAME, 0): key_for(algorithm, fill)}
    return lambda name, version: keys[name, version]


def sealed(algorithm, plain=b"4111 1111", **more):
    return seal(
        algorithm,
        key_for(algorithm),
        more.pop("name", NAME),
        more.pop("context", CONTEXT),
        plain,
        **more,
    )


def test_the_key_sizes_are_256_bit_and_the_siv_uses_two_halves():
    assert [key_size(a) for a in ALGORITHMS] == [32, 32, 32, 64]


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
@pytest.mark.parametrize(
    "plain",
    [b"", b"x", "пароль ☃".encode(), bytes(range(256)) * 4000],
    ids=["empty", "one", "unicode", "one megabyte"],
)
def test_every_algorithm_round_trips(algorithm, plain):
    envelope = sealed(algorithm, plain)
    assert unseal(envelope, lookup(algorithm), CONTEXT) == plain


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_the_header_names_format_algorithm_key_and_version(algorithm):
    envelope = sealed(algorithm, version=3)
    assert envelope[0] == FORMAT == 1
    assert envelope[1] == IDS[algorithm.name]
    header = header_of(envelope)
    assert header.algorithm == algorithm
    assert header.key_name == NAME
    assert header.version == 3


def test_the_key_name_may_be_long_and_not_ascii():
    name = "Клиент." + "ж" * 100
    envelope = sealed(AesGcm256(), name=name)
    assert header_of(envelope).key_name == name
    keys = {(name, 0): key_for(AesGcm256())}
    got = unseal(envelope, lambda n, v: keys[n, v], CONTEXT)
    assert got == b"4111 1111"


@pytest.mark.parametrize(
    "algorithm",
    [AesGcm256(), ChaCha20Poly1305(), AesGcmSiv()],
    ids=lambda a: a.name,
)
def test_the_random_algorithms_seal_one_value_to_different_bytes(algorithm):
    assert sealed(algorithm) != sealed(algorithm)


def test_aes_siv_is_deterministic_for_one_key_context_and_value():
    assert sealed(AesSiv()) == sealed(AesSiv())
    assert sealed(AesSiv()) != sealed(AesSiv(), plain=b"4111 1112")
    assert sealed(AesSiv()) != sealed(AesSiv(), context="Person.other")
    other = seal(AesSiv(), key_for(AesSiv(), 8), NAME, CONTEXT, b"4111 1111")
    assert other != sealed(AesSiv())


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_the_plain_value_is_not_in_the_bytes(algorithm):
    assert b"4111 1111" not in sealed(algorithm)


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_a_key_of_the_wrong_size_is_refused(algorithm):
    expected_size = key_size(algorithm)
    for size in (0, 16, expected_size - 1, expected_size + 1):
        with pytest.raises(UsageError) as caught:
            seal(algorithm, b"k" * size, NAME, CONTEXT, b"v")
        assert algorithm.name in str(caught.value)
        assert f"{expected_size} bytes" in str(caught.value)
        assert "Keys(root=...)" in (caught.value.beanie_hint or "")
    with pytest.raises(UsageError) as caught:
        seal(algorithm, "k" * expected_size, NAME, CONTEXT, b"v")
    assert algorithm.name in str(caught.value)
    assert f"{expected_size} bytes" in str(caught.value)
    assert "Keys(root=...)" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_every_changed_byte_is_found(algorithm):
    envelope = sealed(algorithm)
    for place in range(len(envelope)):
        broken = bytearray(envelope)
        broken[place] ^= 1
        with pytest.raises((StoredDataError, KeyError)):
            unseal(bytes(broken), lookup(algorithm), CONTEXT)


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_a_wrong_key_does_not_open(algorithm):
    envelope = sealed(algorithm)
    with pytest.raises(StoredDataError) as caught:
        unseal(envelope, lookup(algorithm, fill=8), CONTEXT)
    assert "could not be opened" in str(caught.value)
    assert CONTEXT in str(caught.value)
    assert "4111" not in str(caught.value)
    assert "Keys(root=...)" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("algorithm", ALGORITHMS, ids=lambda a: a.name)
def test_a_value_moved_to_another_field_does_not_open(algorithm):
    envelope = sealed(algorithm)
    with pytest.raises(StoredDataError) as caught:
        unseal(envelope, lookup(algorithm), "Person.other")
    assert "Person.other" in str(caught.value)
    assert "could not be opened" in str(caught.value)
    assert "copied from another field" in (caught.value.beanie_hint or "")


def test_a_downgrade_of_the_algorithm_id_is_found():
    envelope = bytearray(sealed(AesGcm256()))
    envelope[1] = IDS["AesGcmSiv"]
    with pytest.raises(StoredDataError) as caught:
        unseal(bytes(envelope), lookup(AesGcm256()), CONTEXT)
    assert "could not be opened" in str(caught.value)
    assert CONTEXT in str(caught.value)
    assert "Keys(root=...)" in (caught.value.beanie_hint or "")


def test_a_newer_format_or_an_unknown_algorithm_says_so():
    envelope = bytearray(sealed(AesGcm256()))
    newer = bytearray(envelope)
    newer[0] = 9
    with pytest.raises(StoredDataError) as caught:
        unseal(bytes(newer), lookup(AesGcm256()), CONTEXT)
    assert "newer" in str(caught.value)
    assert "Update Beanie" in (caught.value.beanie_hint or "")
    unknown = bytearray(envelope)
    unknown[1] = 9
    with pytest.raises(StoredDataError) as caught:
        unseal(bytes(unknown), lookup(AesGcm256()), CONTEXT)
    assert "9" in str(caught.value)
    assert "newer" in str(caught.value)
    assert "Update Beanie" in (caught.value.beanie_hint or "")


def test_the_ids_of_a_public_key_mode_are_reserved():
    reserved = bytearray(sealed(AesGcm256()))
    reserved[1] = 0x80
    with pytest.raises(StoredDataError) as caught:
        unseal(bytes(reserved), lookup(AesGcm256()), CONTEXT)
    assert "not supported yet" in str(caught.value)
    assert "later version" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("cut", [0, 1, 2, 3, 10])
def test_a_short_value_is_an_error_not_an_index_error(cut):
    envelope = sealed(AesGcm256())
    with pytest.raises(StoredDataError) as caught:
        unseal(envelope[:cut], lookup(AesGcm256()), CONTEXT)
    assert "too short" in str(caught.value)
    assert "not written by Beanie" in (caught.value.beanie_hint or "")
    with pytest.raises(StoredDataError) as caught:
        header_of(envelope[: min(cut, 3)])
    assert "too short" in str(caught.value)
    assert "not written by Beanie" in (caught.value.beanie_hint or "")


def test_the_key_version_picks_the_key():
    first = seal(AesGcm256(), b"a" * 32, NAME, CONTEXT, b"v", version=0)
    second = seal(AesGcm256(), b"b" * 32, NAME, CONTEXT, b"v", version=1)
    keys = {(NAME, 0): b"a" * 32, (NAME, 1): b"b" * 32}

    def look(name, version):
        return keys[name, version]

    assert unseal(first, look, CONTEXT) == b"v"
    assert unseal(second, look, CONTEXT) == b"v"
    for bad_version in (-1, 256):
        with pytest.raises(UsageError) as caught:
            seal(
                AesGcm256(),
                b"a" * 32,
                NAME,
                CONTEXT,
                b"v",
                version=bad_version,
            )
        assert "0 to 255" in str(caught.value)
        assert "version of the key" in (caught.value.beanie_hint or "")


def test_the_error_of_a_bad_value_never_holds_the_value_or_the_key():
    envelope = sealed(AesGcm256(), plain=b"SECRET-VALUE")
    with pytest.raises(StoredDataError) as caught:
        unseal(envelope, lookup(AesGcm256(), fill=8), CONTEXT)
    text = repr(caught.value) + str(caught.value)
    assert "SECRET-VALUE" not in text
    assert repr(key_for(AesGcm256(), 8)) not in text
    assert caught.value.__cause__ is None or "SECRET" not in repr(
        caught.value.__cause__
    )


def test_a_missing_cryptography_names_the_extra():
    found = raised(
        {"cryptography"},
        """
        from beanie._encryption import seal
        from beanie.fields import AesGcm256
        seal(AesGcm256(), b"k" * 32, "Person.card", "Person.card", b"v")
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "beanie[encryption]" in found["text"]


def test_an_object_that_is_not_an_algorithm_has_no_key_size():
    with pytest.raises(UsageError) as caught:
        key_size("AesGcm256")
    assert "not an algorithm" in str(caught.value)
    assert "AesGcm256()" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize("name", ["", "x" * 70000])
def test_a_key_name_that_is_empty_or_too_long_is_refused(name):
    with pytest.raises(UsageError) as caught:
        seal(AesGcm256(), b"k" * 32, name, CONTEXT, b"v")
    assert "name of a key" in str(caught.value)
    assert "Person.card" in (caught.value.beanie_hint or "")


def test_a_key_name_that_is_not_text_is_a_stored_data_error():
    envelope = bytes([1, 1, 0, 2, 0xFF, 0xFE, 0]) + b"x" * 40
    with pytest.raises(StoredDataError) as caught:
        header_of(envelope)
    assert "not text" in str(caught.value)
    assert "not written by Beanie" in (caught.value.beanie_hint or "")


def test_a_body_shorter_than_a_nonce_is_a_stored_data_error():
    front = bytes([1, 1, 0, 1]) + b"n" + bytes([0])
    with pytest.raises(StoredDataError) as caught:
        unseal(front + b"short", lambda name, version: b"k" * 32, CONTEXT)
    assert "too short" in str(caught.value)
    assert "not written by Beanie" in (caught.value.beanie_hint or "")
