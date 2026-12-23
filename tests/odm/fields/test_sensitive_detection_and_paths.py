"""Detection of sensitive models, collections, and hidden field paths.

Covers `holds_sensitive`, `SensitivityIndex`, and `hidden_paths`:
- Direct, nested, list, dict, and Optional `Sensitive[T]` fields
- `Link` and `BackLink` traversal to arbitrary depth, including cycles and
  unresolved `ForwardRef` targets
- `SensitivityIndex` collection-level lookup, unknown collections, shared
  collections, and rebuilt indexes
- `hidden_paths` by field name and alias across nested models and Optionals"""

from typing import ForwardRef

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie._sensitive import SensitivityIndex, hidden_paths, holds_sensitive
from beanie.fields import BackLink, Link, Sensitive

pytestmark = pytest.mark.unit


class CleanRecord(Document):
    name: str = ""

    class Settings:
        name = "hs_clean"


class PinRecord(Document):
    pin: Sensitive[int] = Sensitive(0)

    class Settings:
        name = "hs_pin"


class CardPart(BaseModel):
    number: Sensitive[str] = Sensitive("")


class InnerPart(BaseModel):
    card: CardPart = CardPart()


class NestedRecord(Document):
    inner: InnerPart = InnerPart()


class ListCardRecord(Document):
    cards: list[CardPart] = Field(default_factory=list)


class DictCardRecord(Document):
    cards: dict[str, CardPart] = Field(default_factory=dict)


class OptionalCardRecord(Document):
    card: CardPart | None = None


class LinkedPinRecord(Document):
    owner: Link[PinRecord]

    class Settings:
        name = "hs_via_link"


class OptionalLinkedPinRecord(Document):
    owner: Link[PinRecord] | None = None


class ListLinkedPinRecord(Document):
    owners: list[Link[PinRecord]] = Field(default_factory=list)


class DeepLinkedPinRecord(Document):
    middle: Link[LinkedPinRecord]


class LinkedCleanRecord(Document):
    other: Link[CleanRecord]

    class Settings:
        name = "hs_link_to_clean"


class BackLinkedPinRecord(Document):
    pins: list[BackLink[PinRecord]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class NestedLinkPart(BaseModel):
    target: Link[PinRecord]


class LinkInsideNestedRecord(Document):
    holder: NestedLinkPart


class CleanCycleLeft(Document):
    label: str = ""
    other: Link["CleanCycleRight"] | None = None


class CleanCycleRight(Document):
    label: str = ""
    other: Link[CleanCycleLeft] | None = None


class SecretCycleLeft(Document):
    other: Link["SecretCycleRight"] | None = None


class SecretCycleRight(Document):
    pin: Sensitive[int] = Sensitive(0)
    other: Link[SecretCycleLeft] | None = None


class SelfLinkedRecord(Document):
    parent: Link["SelfLinkedRecord"] | None = None


class DanglingLinkRecord(Document):
    other: Link[ForwardRef("DoesNotExistAnywhere")] | None = None


class PaymentCardPart(BaseModel):
    number: Sensitive[str]
    holder: str


class CustomerProfile(BaseModel):
    name: str
    email: Sensitive[str]
    cards: list[PaymentCardPart] = Field(default_factory=list)
    token: Sensitive[str] = Field(alias="tok", default=Sensitive[str]("x"))


def test_model_with_sensitive_field_holds_sensitive_data():
    assert holds_sensitive(PinRecord) is True


def test_model_without_sensitive_field_is_clean():
    assert holds_sensitive(CleanRecord) is False


def test_sensitive_field_in_nested_model_counts():
    assert holds_sensitive(NestedRecord) is True


def test_sensitive_field_inside_list_dict_and_optional_counts():
    assert holds_sensitive(ListCardRecord) is True
    assert holds_sensitive(DictCardRecord) is True
    assert holds_sensitive(OptionalCardRecord) is True


def test_link_and_backlink_to_sensitive_model_count():
    assert holds_sensitive(LinkedPinRecord) is True
    assert holds_sensitive(OptionalLinkedPinRecord) is True
    assert holds_sensitive(ListLinkedPinRecord) is True
    assert holds_sensitive(BackLinkedPinRecord) is True


def test_links_are_followed_recursively():
    assert holds_sensitive(DeepLinkedPinRecord) is True


def test_link_inside_nested_model_is_followed():
    assert holds_sensitive(LinkInsideNestedRecord) is True


def test_link_to_clean_model_is_clean():
    assert holds_sensitive(LinkedCleanRecord) is False


def test_cycle_of_clean_models_ends_and_is_clean():
    assert holds_sensitive(CleanCycleLeft) is False
    assert holds_sensitive(CleanCycleRight) is False
    assert holds_sensitive(SelfLinkedRecord) is False


def test_cycle_with_sensitive_field_is_sensitive_from_every_side():
    assert holds_sensitive(SecretCycleLeft) is True
    assert holds_sensitive(SecretCycleRight) is True


def test_cycle_guard_does_not_leak_between_calls():
    assert holds_sensitive(SecretCycleLeft) is True
    assert holds_sensitive(CleanCycleLeft) is False
    assert holds_sensitive(SecretCycleLeft) is True


def test_sensitivity_index_answers_by_collection_name():
    index = SensitivityIndex.of(
        [CleanRecord, PinRecord, LinkedPinRecord, LinkedCleanRecord]
    )
    assert index.holds_sensitive("hs_clean") is False
    assert index.holds_sensitive("hs_pin") is True
    assert index.holds_sensitive("hs_via_link") is True
    assert index.holds_sensitive("hs_link_to_clean") is False


def test_unknown_collection_counts_as_sensitive():
    index = SensitivityIndex.of([CleanRecord])
    assert index.holds_sensitive("unregistered_collection") is True


def test_shared_collection_is_sensitive_when_any_model_is():
    class PlainSharedRecord(Document):
        title: str = ""

        class Settings:
            name = "hs_shared"

    class SecretSharedRecord(Document):
        pin: Sensitive[int] = Sensitive(0)

        class Settings:
            name = "hs_shared"

    index = SensitivityIndex.of([PlainSharedRecord, SecretSharedRecord])
    assert index.holds_sensitive("hs_shared") is True


def test_rebuilt_sensitivity_index_reflects_updated_model_set():
    class PlainCollectionModel(Document):
        title: str = ""

        class Settings:
            name = "hs_grows"

    before = SensitivityIndex.of([PlainCollectionModel]).holds_sensitive(
        "hs_grows"
    )

    class SensitiveCollectionModel(Document):
        title: str = ""
        pin: Sensitive[int] = Sensitive(0)

        class Settings:
            name = "hs_grows"

    after = SensitivityIndex.of([SensitiveCollectionModel]).holds_sensitive(
        "hs_grows"
    )
    assert (before, after) == (False, True)


def test_unresolved_link_target_counts_as_sensitive():
    assert holds_sensitive(DanglingLinkRecord) is True


def test_hidden_paths_includes_names_and_aliases():
    found = hidden_paths(CustomerProfile)
    assert found == frozenset({"email", "cards.number", "token", "tok"})


def test_hidden_paths_of_unmarked_model_is_empty():
    class PlainProfile(BaseModel):
        count: int = 0

    assert hidden_paths(PlainProfile) == frozenset()


def test_hidden_paths_uses_aliases_at_every_segment():
    class SecretPart(BaseModel):
        secret: Sensitive[str] = Field(
            alias="sec", default=Sensitive[str]("x")
        )

    class OuterProfile(BaseModel):
        inner: SecretPart = Field(alias="in", default_factory=SecretPart)
        either: SecretPart | None = None

    found = hidden_paths(OuterProfile)
    assert found == frozenset(
        {
            "inner.secret",
            "inner.sec",
            "in.secret",
            "in.sec",
            "either.secret",
            "either.sec",
        }
    )
