"""docs/odm/sensitive.md: `Sensitive[T]` discovery, plain generic behavior, edge
cases, and full `Document` insert/save/find/replace roundtrip on real MongoDB."""

import copy
import dataclasses
import json
import logging
import pickle
import traceback
from decimal import Decimal
from typing import (
    Annotated,
    Any,
    Generic,
    Optional,
    TypeVar,
    get_args,
    get_origin,
)

import pytest
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from beanie import Document
from beanie._odm.fields import sensitive_fields
from beanie._odm.fields.sensitive import Mark
from beanie._odm.fields.sensitive_value import MASK, Sensitive, inner_type
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature

SECRET = "s3cret-value-token"
ValueT = TypeVar("ValueT")


class PaymentCardPart(BaseModel):
    number: Sensitive[str]
    holder: str


class PlainCardPart(BaseModel):
    number: str
    holder: str = "ann"


class LinkedOwner(Document):
    secret: Sensitive[str]


class FullSensitiveRecord(Document):
    name: str
    email: Sensitive[str]
    iban: Sensitive[str] | None = None
    phone: Sensitive[str] | None = None
    pin: Sensitive[str] | None = None
    either: Sensitive[int] | str | None = None
    tags: list[Sensitive[str]] = []
    by_name: dict[str, Sensitive[str]] = {}
    card: PaymentCardPart | None = None
    cards: list[PaymentCardPart] = []
    owner: Link[LinkedOwner] | None = None
    plain: str = ""


class RecursiveSecretNode(BaseModel):
    token: Sensitive[str]
    child: Optional["RecursiveSecretNode"] = None


class RecursivePlainNode(BaseModel):
    value: int
    next_node: Optional["RecursivePlainNode"] = None


class DocumentWrapperPart(BaseModel):
    inner: LinkedOwner


class TypedHolder(BaseModel):
    number: Sensitive[int]
    tags: list[Sensitive[str]] = []
    anything: Sensitive[Any] = Sensitive("initial")


class SecretHolder(BaseModel):
    number: Sensitive[int]
    text: Sensitive[str] = Sensitive("")


class TailSensitive(Sensitive[str]):
    def last_four(self) -> str:
        return self.reveal()[-4:]


class TailedRecord(BaseModel):
    tail: TailSensitive


class CustomerDocument(Document):
    name: str
    email: Sensitive[str]
    pin: Sensitive[int] | None = None
    balance: Sensitive[Decimal] = Sensitive(Decimal("0.00"))
    tags: list[Sensitive[str]] = []
    metadata: dict[str, Sensitive[str]] = {}
    card: PlainCardPart | None = None


# discovery and Mark ----------------------------------------------------------


def test_every_place_of_a_marker_is_found():
    found = sensitive_fields(FullSensitiveRecord)
    assert set(found) == {
        "email",
        "iban",
        "phone",
        "pin",
        "either",
        "tags",
        "by_name",
        "card.number",
        "cards.number",
    }
    assert all(isinstance(item, Mark) for item in found.values())


def test_a_field_without_a_marker_and_a_link_are_not_listed():
    found = sensitive_fields(FullSensitiveRecord)
    assert "name" not in found
    assert "plain" not in found
    assert "card.holder" not in found
    assert not any(path.startswith("owner") for path in found)


def test_a_model_that_holds_itself_hides_the_holding_field_as_a_whole():
    assert set(sensitive_fields(RecursiveSecretNode)) == {"token", "child"}


def test_a_model_that_holds_itself_without_markers_is_empty():
    assert sensitive_fields(RecursivePlainNode) == {}


def test_a_document_held_as_a_nested_model_is_not_looked_into():
    assert sensitive_fields(DocumentWrapperPart) == {}


def test_a_marked_model_inside_a_sensitive_field_is_not_looked_into():
    class InnerPart(BaseModel):
        number: Sensitive[str]

    class OuterRecord(BaseModel):
        whole: Sensitive[InnerPart]

    assert set(sensitive_fields(OuterRecord)) == {"whole"}


def test_the_old_marker_form_is_refused_loudly():
    bare: Any = Sensitive
    with pytest.raises(TypeError):
        bare()


def test_a_class_without_init_beanie_is_read_and_cached():
    first = sensitive_fields(FullSensitiveRecord)
    second = sensitive_fields(FullSensitiveRecord)
    assert "email" in first
    assert first is second


def test_a_model_without_markers_gives_an_empty_answer():
    class PlainRecord(BaseModel):
        count: int

    assert sensitive_fields(PlainRecord) == {}


# plain Generic behavior and Mark ---------------------------------------------


def test_sensitive_str_is_a_generic_alias_and_not_a_made_class():
    alias = Sensitive[str]
    assert get_origin(alias) is Sensitive
    assert get_args(alias) == (str,)
    assert not isinstance(alias, type)
    assert "__class_getitem__" not in vars(Sensitive)


def test_a_value_is_an_instance_of_sensitive_itself():
    value = Sensitive[str]("ann@example.com")
    assert type(value) is Sensitive
    assert type(Sensitive[int](5)) is type(value)
    assert value.reveal() == "ann@example.com"


def test_the_direct_constructor_checks_no_type():
    raw: Any = "not a number"
    assert Sensitive[int](raw).reveal() == "not a number"


def test_a_list_of_sensitive_values_is_checked_by_the_schema():
    found = TypeAdapter(list[Sensitive[int]]).validate_python(["1", 2])
    assert [item.reveal() for item in found] == [1, 2]
    with pytest.raises(ValidationError):
        TypeAdapter(list[Sensitive[int]]).validate_python(["bad"])


def test_the_inner_type_of_an_annotation():
    assert inner_type(Sensitive[int]) is int
    assert inner_type(Sensitive) is Any


def test_discovery_gives_a_mark_with_the_inner_type():
    found = sensitive_fields(TypedHolder)
    assert set(found) == {"number", "tags", "anything"}
    assert found["number"] == Mark(inner=int)
    assert found["number"].marker is None
    assert found["anything"].inner is Any


def test_a_mark_is_frozen():
    mark = Mark(inner=int)
    mutable_mark: Any = mark
    with pytest.raises(dataclasses.FrozenInstanceError):
        mutable_mark.inner = str


def test_an_annotated_wrapper_is_still_found():
    class AnnotatedRecord(BaseModel):
        value: Annotated[Sensitive[int], "note"]

    assert sensitive_fields(AnnotatedRecord)["value"].inner is int


# validation doors and edge cases ---------------------------------------------


@pytest.mark.parametrize(
    "build",
    [
        lambda bad: SecretHolder.model_validate({"number": bad}),
        lambda bad: SecretHolder(number=bad),
        lambda bad: SecretHolder.model_validate_json(
            json.dumps({"number": bad})
        ),
        lambda bad: TypeAdapter(Sensitive[int]).validate_python(bad),
        lambda bad: TypeAdapter(Sensitive[int]).validate_json(json.dumps(bad)),
    ],
    ids=["dict", "kwargs", "json", "adapter-python", "adapter-json"],
)
def test_a_bad_value_through_every_door_is_refused_without_the_value(build):
    with pytest.raises(ValidationError) as caught:
        build(SECRET)
    text = str(caught.value) + caught.value.json()
    assert SECRET not in text
    assert "sensitive_invalid" in text


def test_a_good_value_through_dict_and_json_is_wrapped_and_coerced():
    from_dict = SecretHolder.model_validate({"number": "12"})
    from_json = SecretHolder.model_validate_json('{"number": "12"}')
    for found in (from_dict, from_json):
        assert type(found.number) is Sensitive
        assert found.number.reveal() == 12


def test_any_and_the_bare_class_take_any_value():
    bare_sensitive: Any = Sensitive

    class FreeRecord(BaseModel):
        untyped: bare_sensitive
        any_value: Sensitive[Any]

    found = FreeRecord.model_validate(
        {"untyped": {"key": [1]}, "any_value": object}
    )
    assert found.untyped.reveal() == {"key": [1]}
    assert found.any_value.reveal() is object
    assert sensitive_fields(FreeRecord) == {
        "untyped": Mark(inner=Any),
        "any_value": Mark(inner=Any),
    }


def test_a_type_variable_is_filled_by_the_generic_model():
    class GenericBox(BaseModel, Generic[ValueT]):
        value: Sensitive[ValueT]

    assert GenericBox[int].model_validate({"value": "5"}).value.reveal() == 5
    with pytest.raises(ValidationError):
        GenericBox[int].model_validate({"value": "invalid"})
    assert GenericBox.model_validate({"value": "5"}).value.reveal() == "5"


def test_a_tuple_value_is_checked_by_the_inner_type():
    class PairRecord(BaseModel):
        pair: Sensitive[tuple[int, str]]

    assert PairRecord.model_validate(
        {"pair": ("1", "alpha")}
    ).pair.reveal() == (
        1,
        "alpha",
    )
    with pytest.raises(ValidationError):
        PairRecord.model_validate({"pair": (1,)})


def test_a_nested_generic_is_validated_deeply_and_kept_as_models():
    class WalletRecord(BaseModel):
        cards: Sensitive[list[PlainCardPart]]
        by_name: Sensitive[dict[str, PlainCardPart]] = Sensitive({})

    wallet = WalletRecord.model_validate(
        {
            "cards": [{"number": "4111"}, PlainCardPart(number="5500")],
            "by_name": {"primary": {"number": "1"}},
        }
    )
    cards = wallet.cards.reveal()
    assert [type(card) for card in cards] == [PlainCardPart, PlainCardPart]
    assert wallet.by_name.reveal()["primary"].number == "1"
    assert "4111" not in repr(wallet)
    assert "4111" not in wallet.model_dump_json()
    with pytest.raises(ValidationError) as caught:
        WalletRecord.model_validate(
            {"cards": [{"number": SECRET, "holder": []}]}
        )
    assert SECRET not in str(caught.value)
    assert sensitive_fields(WalletRecord)["cards"] == Mark(
        inner=list[PlainCardPart]
    )


def test_sensitive_of_sensitive_keeps_the_inner_wrapper_masked():
    class NestedSensitiveRecord(BaseModel):
        value: Sensitive[Sensitive[str]]

    found = NestedSensitiveRecord.model_validate({"value": "hidden"})
    assert type(found.value) is Sensitive
    assert type(found.value.reveal()) is Sensitive
    assert found.value.reveal().reveal() == "hidden"
    assert "hidden" not in repr(found)
    assert (
        sensitive_fields(NestedSensitiveRecord)["value"].inner
        == Sensitive[str]
    )


def test_a_subclass_keeps_the_parameter_of_its_base():
    class IntToken(Sensitive[int]):
        pass

    class ChildToken(IntToken):
        pass

    class TokenRecord(BaseModel):
        token: ChildToken

    parsed = TokenRecord.model_validate({"token": "3"})
    assert parsed.token.reveal() == 3
    assert type(parsed.token) is ChildToken
    with pytest.raises(ValidationError):
        TokenRecord.model_validate({"token": "invalid"})
    assert sensitive_fields(TokenRecord)["token"].inner is int


# mask in logging, traceback, and nested dumps --------------------------------


def test_the_mask_shows_in_logging(caplog: pytest.LogCaptureFixture):
    value = Sensitive[str](SECRET)
    log = logging.getLogger("sensitive-edge-logger")
    with caplog.at_level(logging.INFO, logger="sensitive-edge-logger"):
        log.info("value is %s and %r", value, value)
        log.info(
            "holder %s",
            SecretHolder.model_validate({"number": 1, "text": SECRET}),
        )
        log.info("as arg", extra={"masked": str(value)})
    assert SECRET not in caplog.text
    assert MASK in caplog.text


def test_the_mask_shows_in_a_traceback():
    value = Sensitive[str](SECRET)
    try:
        raise ValueError(f"bad {value}", value)
    except ValueError:
        text = "".join(traceback.format_exc())
    assert SECRET not in text
    try:
        SecretHolder.model_validate({"number": SECRET})
    except ValidationError:
        assert SECRET not in traceback.format_exc()


def test_the_dump_of_a_nested_list_dict_and_any_field_is_masked():
    class ContainerRecord(BaseModel):
        many: list[Sensitive[str]]
        named: dict[str, Sensitive[str]]
        loose: Any
        nested: SecretHolder | None = None

    found = ContainerRecord.model_validate(
        {
            "many": [SECRET],
            "named": {"entry": SECRET},
            "loose": Sensitive(SECRET),
            "nested": SecretHolder.model_validate(
                {"number": 1, "text": SECRET}
            ),
        }
    )
    dumped = found.model_dump_json()
    assert SECRET not in dumped
    assert dumped.count(MASK) == 5
    assert SECRET not in repr(found)


# subclasses ------------------------------------------------------------------


@pytest.mark.parametrize(
    "how",
    [
        copy.copy,
        copy.deepcopy,
        lambda value: pickle.loads(pickle.dumps(value)),
    ],
    ids=["copy", "deepcopy", "pickle"],
)
def test_a_subclass_stays_the_subclass_through_copy_and_pickle(how):
    value = TailedRecord.model_validate({"tail": "abcdefgh"}).tail
    again = how(value)
    assert type(again) is TailSensitive
    assert again.last_four() == "efgh"
    assert repr(again) == f"TailSensitive('{MASK}')"


def test_a_model_with_a_subclass_field_round_trips():
    holder = TailedRecord.model_validate({"tail": "abcdefgh"})
    for again in (copy.deepcopy(holder), pickle.loads(pickle.dumps(holder))):
        assert type(again.tail) is TailSensitive
        assert again.tail.last_four() == "efgh"


def test_equality_ignores_a_subclass():
    assert TailSensitive("abc") == Sensitive("abc")
    assert Sensitive("abc") == TailSensitive("abc")
    assert TailSensitive("abc") != Sensitive("abd")


# shapes, defaults, assignment validation, Decimal, SecretStr -----------------


def test_optional_union_list_dict_and_annotated_fields():
    class ShapesRecord(BaseModel):
        maybe: Sensitive[int] | None = None
        either: Sensitive[int] | Sensitive[str] = Sensitive(0)
        many: list[Sensitive[int]] = []
        named: dict[str, Sensitive[int]] = {}
        noted: Annotated[
            Sensitive[int], "a note", Field(description="desc")
        ] = Sensitive(0)
        union_none: Sensitive[int] | None = None

    found = ShapesRecord.model_validate(
        {
            "maybe": "1",
            "either": "2",
            "many": ["3"],
            "named": {"entry": "4"},
            "noted": "5",
            "union_none": 6,
        }
    )
    assert found.maybe is not None
    assert found.maybe.reveal() == 1
    assert found.either.reveal() == "2"
    assert found.many[0].reveal() == 3
    assert found.named["entry"].reveal() == 4
    assert found.noted.reveal() == 5
    assert found.union_none is not None
    assert found.union_none.reveal() == 6
    assert ShapesRecord().maybe is None
    assert set(sensitive_fields(ShapesRecord)) == {
        "maybe",
        "either",
        "many",
        "named",
        "noted",
        "union_none",
    }
    with pytest.raises(ValidationError) as caught:
        ShapesRecord.model_validate({"many": [SECRET]})
    assert SECRET not in str(caught.value)


def test_defaults_are_kept_as_they_are_and_not_checked():
    unchecked_default: Any = Sensitive("not checked")

    class DefaultsRecord(BaseModel):
        plain: Sensitive[int] = Sensitive(1)
        wrong: Sensitive[int] = unchecked_default
        made: Sensitive[list[int]] = Field(
            default_factory=lambda: Sensitive([])
        )
        none: Sensitive[int] | None = None

    found = DefaultsRecord()
    assert found.plain.reveal() == 1
    assert found.wrong.reveal() == "not checked"
    assert found.made.reveal() == []
    assert found.none is None
    assert found.made is not DefaultsRecord().made


def test_a_default_that_is_checked_when_the_model_asks_for_it():
    unchecked_default: Any = Sensitive("bad")

    class CheckedDefaultRecord(BaseModel):
        value: Sensitive[int] = Field(
            default=unchecked_default, validate_default=True
        )

    with pytest.raises(ValidationError):
        CheckedDefaultRecord()


def test_an_assignment_check_follows_the_model_setting():
    class LiveValidatedRecord(BaseModel):
        model_config = {"validate_assignment": True}
        value: Sensitive[int] = Sensitive(0)

    live: Any = LiveValidatedRecord()
    live.value = "7"
    assert live.value.reveal() == 7
    with pytest.raises(ValidationError) as caught:
        live.value = SECRET
    assert SECRET not in str(caught.value)


def test_decimal_passes_through_the_inner_schema():
    class MoneyRecord(BaseModel):
        amount: Sensitive[Decimal]

    assert MoneyRecord.model_validate(
        {"amount": "1.50"}
    ).amount.reveal() == Decimal("1.50")
    assert MoneyRecord.model_validate(
        {"amount": 2}
    ).amount.reveal() == Decimal(2)


# real MongoDB Document insert / save / find / replace roundtrip --------------


async def test_document_insert_find_save_replace_roundtrip_on_mongodb():
    async with init(CustomerDocument):
        customer = CustomerDocument.model_validate(
            {
                "name": "Ann",
                "email": "ann@example.com",
                "pin": "4321",
                "balance": "19.95",
                "tags": ["vip", "gold"],
                "metadata": {"backup": "backup@example.com"},
                "card": {"number": "4111", "holder": "Ann"},
            }
        )
        await customer.insert()

        raw = await CustomerDocument.get_pymongo_collection().find_one(
            {"_id": customer.id}
        )
        assert raw is not None
        assert raw["email"] == "ann@example.com"
        assert raw["pin"] == 4321
        assert raw["tags"] == ["vip", "gold"]
        assert raw["metadata"] == {"backup": "backup@example.com"}

        found = await CustomerDocument.find_one(
            CustomerDocument.email == "ann@example.com"
        )
        assert found is not None
        assert isinstance(found.email, Sensitive)
        assert found.email.reveal() == "ann@example.com"
        assert found.pin is not None
        assert found.pin.reveal() == 4321
        assert found.balance.reveal() == Decimal("19.95")
        assert [tag.reveal() for tag in found.tags] == ["vip", "gold"]
        assert found.metadata["backup"].reveal() == "backup@example.com"
        assert "ann@example.com" not in repr(found)
        assert "ann@example.com" not in found.model_dump_json()

        found.email = Sensitive[str]("ann.new@example.com")
        found.pin = None
        await found.save()

        after_save = await CustomerDocument.get(customer.id)
        assert after_save is not None
        assert after_save.email.reveal() == "ann.new@example.com"
        assert after_save.pin is None

        after_save.email = Sensitive[str]("ann.replaced@example.com")
        after_save.balance = Sensitive[Decimal](Decimal("42.50"))
        await after_save.replace()

        after_replace = await CustomerDocument.get(customer.id)
        assert after_replace is not None
        assert after_replace.email.reveal() == "ann.replaced@example.com"
        assert after_replace.balance.reveal() == Decimal("42.50")
