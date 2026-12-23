"""Unit tests for `beanie.notebook._kernel.scrub.Scrubber`: nested hashable
containers (tuples, sets, frozensets, tuple dict keys) and single-pass mask
replacement."""

from __future__ import annotations

import json
from urllib.parse import quote_plus

import pytest

from beanie.notebook._kernel.scrub import MASK, Scrubber, for_uri

pytestmark = pytest.mark.unit


def test_scrubber_value_preserves_and_scrubs_tuples_sets_and_frozensets() -> (
    None
):
    scrubber = Scrubber(["topsecret"])
    assert scrubber.value((1, "topsecret")) == (1, MASK)
    assert scrubber.value({(1, "topsecret")}) == {(1, MASK)}
    assert scrubber.value(frozenset({frozenset({"topsecret"})})) == frozenset(
        {frozenset({MASK})}
    )
    assert scrubber.value({(1, "topsecret"): "topsecret"}) == {(1, MASK): MASK}
    assert scrubber.value({"topsecret": ["topsecret", 42, None]}) == {
        MASK: [MASK, 42, None]
    }


@pytest.mark.parametrize("password", ["hidden", "login"])
def test_scrubber_replaces_in_one_pass_without_corrupting_inserted_mask(
    password: str,
) -> None:
    uri = "://".join(("mongodb", f"u:{password}@db.example/app"))
    scrubber = Scrubber([uri], password=password)
    assert scrubber.text(f"uri={uri}") == f"uri={MASK}"
    assert scrubber.value(f"uri={uri}".encode()) == f"uri={MASK}".encode()


@pytest.mark.parametrize("secrets", [[], [""]])
def test_empty_scrubber_leaves_text_and_bytes_unchanged(
    secrets: list[str],
) -> None:
    scrubber = Scrubber(secrets)
    assert scrubber.text("hello world") == "hello world"
    assert scrubber.value(b"hello world") == b"hello world"


def test_for_uri_scrubs_unquote_plus_password_matching_pymongo() -> None:
    uri = "://".join(("mongodb", "app:Long+Enough+Pw@db.example/shop"))
    scrubber = for_uri(uri)
    assert (
        scrubber.text("auth failed for app / Long Enough Pw")
        == f"auth failed for app / {MASK}"
    )
    assert scrubber.text("raw Long+Enough+Pw") == f"raw {MASK}"


def test_for_uri_scrubs_over_encoded_raw_password_in_either_hex_case() -> None:
    uri = "://".join(("mongodb", "app:pa%7Ess%2Dword%21@h/shop"))
    scrubber = for_uri(uri)
    assert (
        scrubber.text("userinfo app:pa%7Ess%2Dword%21")
        == f"userinfo app:{MASK}"
    )
    assert (
        scrubber.text("userinfo app:pa%7ess%2dword%21")
        == f"userinfo app:{MASK}"
    )
    assert scrubber.text("decoded pa~ss-word!") == f"decoded {MASK}"


def test_for_uri_scrubs_repr_and_json_escaped_password_forms() -> None:
    password = "pa'ss\\word\u00e9"
    uri = "://".join(("mongodb", f"app:{quote_plus(password)}@h/shop"))
    scrubber = for_uri(uri)

    rendered_repr = scrubber.text(repr({"password": password}))
    assert rendered_repr == f"{{'password': \"{MASK}\"}}"

    rendered_json_ascii = scrubber.text(
        json.dumps({"password": password}, ensure_ascii=True)
    )
    assert rendered_json_ascii == f'{{"password": "{MASK}"}}'

    rendered_json_utf8 = scrubber.text(
        json.dumps({"password": password}, ensure_ascii=False)
    )
    assert rendered_json_utf8 == f'{{"password": "{MASK}"}}'


def test_for_uri_scrubs_password_with_both_quote_kinds_in_repr_and_json() -> (
    None
):
    password = "pa'ss\"word\\end"
    uri = "://".join(("mongodb", f"app:{quote_plus(password)}@h/shop"))
    scrubber = for_uri(uri)

    rendered_repr = scrubber.text(repr(password))
    assert MASK in rendered_repr
    assert "word" not in rendered_repr

    rendered_json = scrubber.text(json.dumps(password))
    assert MASK in rendered_json
    assert "word" not in rendered_json


def test_for_uri_does_not_scrub_short_standalone_password_forms() -> None:
    uri = "://".join(("mongodb", "app:a+b@h/shop"))
    scrubber = for_uri(uri)
    assert scrubber.text(f"uri={uri}") == f"uri={MASK}"
    assert scrubber.text("a b and a+b") == "a b and a+b"
