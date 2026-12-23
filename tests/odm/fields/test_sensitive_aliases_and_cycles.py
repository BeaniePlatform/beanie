"""docs/odm/sensitive.md: `sensitive_fields` and `holds_sensitive` see through
type aliases, pydantic dataclasses, standard dataclasses, and `TypedDict`, and
terminate safely on recursive aliases and self-referential dataclasses."""

import dataclasses
from typing import Annotated, TypeVar

import pytest
from pydantic import BaseModel
from pydantic.dataclasses import dataclass as pydantic_dataclass
from typing_extensions import TypeAliasType, TypedDict

from beanie import Document
from beanie._odm.fields.sensitive import Mark, _marks_of, sensitive_fields
from beanie._sensitive import holds_sensitive
from beanie.fields import Link, Sensitive

pytestmark = pytest.mark.unit

ItemT = TypeVar("ItemT")

AlphaAlias = TypeAliasType("AlphaAlias", "list[BetaAlias] | Sensitive[str]")
BetaAlias = TypeAliasType("BetaAlias", "dict[str, AlphaAlias]")
RecursiveGenericAlias = TypeAliasType(
    "RecursiveGenericAlias",
    "list[RecursiveGenericAlias[ItemT]] | Sensitive[str]",
    type_params=(ItemT,),
)

SecretAlias = TypeAliasType("SecretAlias", Sensitive[str])
SecretListAlias = TypeAliasType("SecretListAlias", list[SecretAlias])
OptionalSecretAlias = TypeAliasType("OptionalSecretAlias", SecretAlias | None)
TreeAlias = TypeAliasType("TreeAlias", "list[TreeAlias] | Sensitive[str]")


class MutualAliasRecord(BaseModel):
    entry: AlphaAlias


@dataclasses.dataclass
class TreeNode:
    secret: Sensitive[str]
    child: "TreeNode | None" = None


class TreeNodeRecord(BaseModel):
    node: TreeNode


class SecretVault(Document):
    token: Sensitive[str] = Sensitive("vault-token")


LinkedVaultAlias = TypeAliasType("LinkedVaultAlias", Link[SecretVault])


@dataclasses.dataclass
class VaultPointer:
    vault: Link[SecretVault] | None = None


class AliasLinkedRecord(Document):
    vault: LinkedVaultAlias | None = None


class DataclassLinkedRecord(Document):
    pointer: VaultPointer | None = None


class CleanRecord(Document):
    name: str = ""


@pydantic_dataclass
class PydanticCard:
    number: Sensitive[str]
    holder: str = ""


@dataclasses.dataclass
class StandardCard:
    number: Sensitive[str]


class TokenBag(TypedDict):
    token: Sensitive[str]
    label: str


class NestedSecretPart(BaseModel):
    secret: Sensitive[str]


class AliasContainer(Document):
    plain: Sensitive[str] = Sensitive("plain-value")
    aliased: SecretAlias = Sensitive("alias-value")
    many: SecretListAlias = []
    maybe: OptionalSecretAlias = None
    annotated: Annotated[SecretAlias, "doc"] = Sensitive("noted-value")
    card: PydanticCard | None = None
    legacy_card: StandardCard | None = None
    bag: TokenBag | None = None
    inner: NestedSecretPart | None = None
    tree: TreeAlias = Sensitive("tree-value")
    name: str = ""


class UnmarkedRecord(Document):
    quantity: int = 0


# cycle safety ----------------------------------------------------------------


def test_two_aliases_that_hold_each_other_end():
    assert "entry" in sensitive_fields(MutualAliasRecord)


def test_a_dataclass_that_holds_itself_ends():
    assert "node.secret" in sensitive_fields(TreeNodeRecord)


def test_a_generic_alias_that_holds_itself_ends():
    marks, _ = _marks_of(RecursiveGenericAlias[int])
    assert len(marks) == 1


# detector through aliases and dataclasses ------------------------------------


def test_the_detector_follows_a_link_behind_an_alias():
    assert holds_sensitive(AliasLinkedRecord) is True


def test_the_detector_follows_a_link_inside_a_dataclass():
    assert holds_sensitive(DataclassLinkedRecord) is True


def test_a_clean_model_still_holds_nothing():
    assert holds_sensitive(CleanRecord) is False


# discovery behind aliases, dataclasses, TypedDict, and nested models ---------


def test_a_plain_field_is_found():
    assert "plain" in sensitive_fields(AliasContainer)


@pytest.mark.parametrize(
    "path", ["aliased", "many", "maybe", "annotated", "tree"]
)
def test_a_field_behind_a_type_alias_is_found(path: str):
    assert path in sensitive_fields(AliasContainer)


def test_a_field_inside_a_pydantic_dataclass_is_found():
    found = sensitive_fields(AliasContainer)
    assert "card.number" in found
    assert "card.holder" not in found


def test_a_field_inside_a_standard_dataclass_is_found():
    assert "legacy_card.number" in sensitive_fields(AliasContainer)


def test_a_field_inside_a_typed_dict_is_found():
    found = sensitive_fields(AliasContainer)
    assert "bag.token" in found
    assert "bag.label" not in found


def test_a_nested_model_is_still_found():
    assert "inner.secret" in sensitive_fields(AliasContainer)


def test_a_field_that_is_not_sensitive_is_not_found():
    assert "name" not in sensitive_fields(AliasContainer)


def test_assigning_a_plain_value_to_an_alias_field_hides_it_in_repr():
    holder = AliasContainer()
    holder.aliased = "assigned-secret"
    assert "assigned-secret" not in repr(holder)
    assert "assigned-secret" not in str(holder)
    assert isinstance(holder.aliased, Sensitive)


def test_the_mark_of_an_alias_field_names_the_inner_type():
    mark = sensitive_fields(AliasContainer)["aliased"]
    assert isinstance(mark, Mark)
    assert mark.inner is str


def test_a_model_without_marks_gives_nothing():
    assert sensitive_fields(UnmarkedRecord) == {}
