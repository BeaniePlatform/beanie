"""Built-in and custom identifier normalization and validation."""

import pytest

from beanie.auth import IdentifierKind, Identifiers
from beanie.exceptions import IdentifierError

pytestmark = pytest.mark.unit


def test_email_is_lowercased_and_trimmed() -> None:
    assert (
        Identifiers.email().prepare("  Ann@Example.COM ") == "ann@example.com"
    )


@pytest.mark.parametrize(
    "bad",
    ["", "no-at-sign", "a@b", "@example.com", "a b@example.com", "a@@b.c"],
)
def test_email_rejects_what_is_not_an_address(bad: str) -> None:
    with pytest.raises(IdentifierError, match=r"empty|e-mail address"):
        Identifiers.email().prepare(bad)


@pytest.mark.parametrize(
    "address",
    ["first\x00.last@example.test", "first.last@exam\x7fple.test"],
    ids=["local-part-nul", "domain-del"],
)
def test_email_rejects_ascii_control_characters(address: str) -> None:
    with pytest.raises(
        IdentifierError, match="control or format character"
    ) as caught:
        Identifiers.email().prepare(address)
    assert "control or format character" in (caught.value.beanie_hint or "")


@pytest.mark.parametrize(
    "address",
    ["first\u0081.last@example.test", "first.last@exam\u200bple.test"],
    ids=["unicode-control", "unicode-format"],
)
def test_email_rejects_unicode_control_and_format_characters(
    address: str,
) -> None:
    with pytest.raises(
        IdentifierError, match="control or format character"
    ) as caught:
        Identifiers.email().prepare(address)
    assert "control or format character" in (caught.value.beanie_hint or "")


def test_username_is_case_folded_and_checked() -> None:
    kind = Identifiers.username(min_length=3)
    assert kind.prepare(" Ann_01 ") == "ann_01"
    with pytest.raises(IdentifierError, match="3"):
        kind.prepare("ab")


@pytest.mark.parametrize("bad", ["has space", "semi;colon", "ünï", "a" * 65])
def test_username_allows_letters_digits_and_a_few_marks(bad: str) -> None:
    with pytest.raises(IdentifierError, match="username"):
        Identifiers.username().prepare(bad)


def test_phone_is_made_e164() -> None:
    kind = Identifiers.phone()
    assert kind.prepare("+351 912-345-678") == "+351912345678"
    assert kind.prepare("+1 (415) 555-0100") == "+14155550100"


@pytest.mark.parametrize(
    "bad", ["912345678", "+12", "+1234567890123456", "+abc"]
)
def test_phone_must_be_international(bad: str) -> None:
    with pytest.raises(IdentifierError, match="international"):
        Identifiers.phone().prepare(bad)


def test_a_kind_of_your_own() -> None:
    kind = IdentifierKind(
        "employee",
        normalize=str.upper,
        validate=lambda value: value.startswith("E-") or _fail(),
    )
    assert kind.prepare("e-1001") == "E-1001"
    with pytest.raises(IdentifierError, match="E-"):
        kind.prepare("1001")


def _fail() -> None:
    raise IdentifierError("an employee id starts with E-")


def test_the_name_of_the_kind_is_kept() -> None:
    assert Identifiers.email().name == "email"
    assert Identifiers.username().name == "username"
    assert Identifiers.phone().name == "phone"
