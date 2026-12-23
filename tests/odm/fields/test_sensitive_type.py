"""docs/odm/sensitive.md: `Sensitive[T]` wrapper behavior, masking, `.reveal()`,
only `Sensitive[T]` marks a field, `SecretStr` as a plain pydantic type, and
`Sensitive` values inside `Any` containers."""

import ast
import copy
import json
import pickle
from typing import Annotated, Any

import pytest
from pydantic import (
    BaseModel,
    SecretBytes,
    SecretStr,
    TypeAdapter,
    ValidationError,
)

from beanie import Document
from beanie._odm.fields.sensitive import sensitive_fields
from beanie._odm.fields.sensitive_value import MASK, Sensitive
from beanie.exceptions import BeanieError, UsageError
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

PYDANTIC_MASK = "**********"


class CardPart(BaseModel):
    number: str


class CustomerRecord(BaseModel):
    email: Sensitive[str]
    age: Sensitive[int] | None = None
    cards: Sensitive[list[CardPart]] | None = None
    other: Any = None


def make_customer(**data: Any) -> CustomerRecord:
    return CustomerRecord.model_validate(data)


class MixedSecretsRecord(BaseModel):
    token: SecretStr
    blob: SecretBytes
    optional: SecretStr | None = None
    listed: list[SecretStr] = []
    email: Sensitive[str]


class InnerSecretPart(BaseModel):
    key: SecretStr
    pin: Sensitive[str]


class OuterSecretRecord(BaseModel):
    inner: InnerSecretPart


class LoginRecord(BaseModel):
    name: str
    password: SecretStr


class LoginAccount(Document):
    name: str
    password: SecretStr


class LooseContainer(BaseModel):
    anything: Any = None
    mapping: dict[str, Any] = {}
    listing: list[Any] = []
    thing: object = None


class AuditEvent(Document):
    name: str
    payload: dict[str, Any] = {}


def make_loose() -> LooseContainer:
    return LooseContainer(
        anything=Sensitive[str]("secret-one"),
        mapping={"token": Sensitive("secret-two"), "plain": "visible"},
        listing=[Sensitive[int](7), 8],
        thing=Sensitive("secret-three"),
    )


# showing ---------------------------------------------------------------------


def test_repr_str_and_format_show_the_mask_only():
    secret = "ann@example.com"
    value = Sensitive[str](secret)
    customer = make_customer(email=secret)
    forms = [
        repr(value),
        str(value),
        f"{value}",
        f"{value!r}",
        f"{value:>20}",
        "%s".__mod__(value),
        "%r".__mod__(value),
        format(value, ""),
        format(value, ">20"),
        repr(customer),
        str(customer),
        repr([value]),
        repr({"token": value}),
        repr(customer.model_fields_set),
    ]
    assert all(secret not in text for text in forms)
    assert str(value) == MASK
    assert f"{value}" == MASK
    assert format(value, ">20") == f"{MASK:>20}"
    assert repr(value) == f"Sensitive('{MASK}')"


def test_reveal_gives_the_real_value():
    assert Sensitive[str]("ann@example.com").reveal() == "ann@example.com"
    assert Sensitive[list[int]]([1, 2]).reveal() == [1, 2]


def test_the_type_is_not_a_str_and_hides_its_size():
    value: Any = Sensitive[str]("secret")
    assert not isinstance(value, str)
    with pytest.raises(TypeError):
        len(value)
    with pytest.raises(TypeError):
        iter(value)
    assert bool(Sensitive[str]("")) is True


def test_the_value_of_a_model_repr_is_masked():
    customer = make_customer(email="ann@example.com")
    assert "ann@example.com" not in repr(customer)
    assert "ann@example.com" not in str(customer)
    assert MASK in repr(customer)


# the parameter ---------------------------------------------------------------


def test_the_field_checks_the_type_without_echoing_the_value():
    class PinHolder(BaseModel):
        number: Sensitive[int]

    bad: Any = "not a number 12345"
    with pytest.raises(ValidationError) as caught:
        PinHolder(number=bad)
    error_text = str(caught.value)
    assert "12345" not in error_text
    assert "not a number" not in error_text
    assert "sensitive_invalid" in error_text
    assert "int_parsing" in error_text


def test_a_wrapper_given_to_the_constructor_is_unwrapped_once():
    inner = Sensitive[str]("token-value")
    assert Sensitive[str](inner).reveal() == "token-value"


def test_the_parameter_is_an_alias_of_the_one_class():
    assert Sensitive[str] == Sensitive[str]
    assert Sensitive[str] != Sensitive[int]
    assert isinstance(Sensitive[str]("token"), Sensitive)
    assert isinstance(Sensitive[int]("token"), Sensitive)


def test_no_parameter_means_any_value():
    assert Sensitive("token").reveal() == "token"
    assert Sensitive({"code": 1}).reveal() == {"code": 1}


def test_a_parametrized_class_is_not_parametrized_again():
    parametrized: Any = Sensitive[str]
    with pytest.raises(TypeError):
        parametrized[int]


def test_a_tuple_of_types_is_refused_by_typing():
    wide: Any = Sensitive
    with pytest.raises(TypeError, match="Too many arguments"):
        wide[str, int]


def test_a_parameter_that_cannot_be_a_cache_key_still_works():
    kind: Any = Annotated[str, ["not hashable"]]
    wrapper: Any = Sensitive[kind]
    value = wrapper("token")
    assert value.reveal() == "token"


# comparing and immutability --------------------------------------------------


def test_equal_to_a_plain_value_and_to_another_wrapper():
    value = Sensitive[str]("alpha")
    none_value: Any = None
    assert value == "alpha"
    assert value == Sensitive("alpha")
    assert value == Sensitive[str]("alpha")
    assert value == Sensitive[int]("alpha")
    assert value != "beta"
    assert value != Sensitive[str]("beta")
    assert value != none_value
    assert value != 1
    assert Sensitive(1) == 1.0


def test_a_value_cannot_be_changed_or_deleted():
    value: Any = Sensitive[str]("alpha")
    with pytest.raises(UsageError) as set_err:
        value._value = "beta"
    assert isinstance(set_err.value, BeanieError)
    assert "a Sensitive value cannot be changed" in str(set_err.value)
    assert "Sensitive(...)" in set_err.value.beanie_hint

    with pytest.raises(UsageError) as extra_err:
        value.other = 1
    assert "a Sensitive value cannot be changed" in str(extra_err.value)
    assert "Sensitive(...)" in extra_err.value.beanie_hint

    with pytest.raises(UsageError) as del_err:
        del value._value
    assert "a Sensitive value cannot be changed" in str(del_err.value)
    assert "Sensitive(...)" in del_err.value.beanie_hint
    assert value.reveal() == "alpha"


def test_not_hashable():
    value = Sensitive[str]("alpha")
    with pytest.raises(TypeError):
        hash(value)
    with pytest.raises(TypeError):
        {value}
    with pytest.raises(TypeError):
        {value: 1}


# in a model ------------------------------------------------------------------


def test_a_field_validates_a_plain_value_and_a_wrapper():
    assert (
        make_customer(email="ann@example.com").email.reveal()
        == "ann@example.com"
    )
    assert (
        make_customer(email=Sensitive[str]("ann@example.com")).email.reveal()
        == "ann@example.com"
    )
    assert isinstance(make_customer(email="ann@example.com").email, Sensitive)


def test_a_field_checks_the_inner_type():
    with pytest.raises(ValidationError):
        make_customer(email=5)
    with pytest.raises(ValidationError):
        make_customer(email="ann@example.com", age="not-an-age")


def test_a_field_of_a_nested_model_list():
    customer = make_customer(
        email="ann@example.com", cards=[{"number": "4111"}]
    )
    assert customer.cards is not None
    assert customer.cards.reveal()[0].number == "4111"


def test_the_python_dump_holds_the_wrapper():
    customer = make_customer(email="ann@example.com")
    dumped = customer.model_dump()
    assert isinstance(dumped["email"], Sensitive)
    assert dumped["email"].reveal() == "ann@example.com"
    assert dumped["age"] is None


def test_the_json_dumps_show_the_mask():
    customer = make_customer(
        email="ann@example.com", age=40, cards=[{"number": "4111"}]
    )
    for text in (
        customer.model_dump_json(),
        str(customer.model_dump(mode="json")),
        TypeAdapter(CustomerRecord).dump_json(customer).decode(),
        str(TypeAdapter(CustomerRecord).dump_python(customer, mode="json")),
    ):
        assert "ann@example.com" not in text
        assert "4111" not in text
        assert "40" not in text.replace(MASK, "")
        assert MASK in text


def test_a_wrapper_inside_any_is_masked_by_the_json_dump_not_leaked():
    customer = make_customer(
        email="ann@example.com", other=Sensitive[str]("secret@example.com")
    )
    assert "secret@example.com" not in customer.model_dump_json()
    assert customer.model_dump(mode="json")["other"] == MASK
    assert isinstance(customer.model_dump()["other"], Sensitive)


def test_a_json_text_is_validated():
    customer = CustomerRecord.model_validate_json(
        '{"email": "ann@example.com", "age": 3}'
    )
    assert customer.email.reveal() == "ann@example.com"
    assert customer.age is not None
    assert customer.age.reveal() == 3


# the mask as an input --------------------------------------------------------


def test_the_mask_is_refused_as_an_input_of_a_field():
    with pytest.raises(ValidationError) as caught:
        make_customer(email=MASK)
    assert "email" in str(caught.value)
    assert "mask" in str(caught.value)


def test_the_mask_is_refused_inside_a_container():
    with pytest.raises(ValidationError) as val_err:
        make_customer(email="ann@example.com", cards=[{"number": MASK}])
    assert "mask" in str(val_err.value)
    with pytest.raises(UsageError) as caught:
        Sensitive[list[str]](["alpha", MASK])
    assert "the text of the mask is not a value" in str(caught.value)
    assert ".reveal()" in caught.value.beanie_hint


def test_the_mask_is_refused_by_the_constructor():
    with pytest.raises(UsageError) as caught:
        Sensitive[str](MASK)
    assert "the text of the mask is not a value" in str(caught.value)
    assert ".reveal()" in caught.value.beanie_hint


def test_stored_data_with_the_mask_text_stays_readable():
    customer = CustomerRecord.model_validate(
        {"email": MASK}, context={"beanie_stored": True}
    )
    assert customer.email.reveal() == MASK


# copying ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "how",
    [
        copy.copy,
        copy.deepcopy,
        lambda value: pickle.loads(pickle.dumps(value)),
        lambda value: pickle.loads(pickle.dumps(value, protocol=0)),
        lambda value: pickle.loads(pickle.dumps(value, protocol=5)),
    ],
    ids=["copy", "deepcopy", "pickle-default", "pickle-0", "pickle-5"],
)
def test_copy_deepcopy_and_pickle_keep_the_value(how):
    value = Sensitive[list[int]]([1, 2])
    other = how(value)
    assert type(other) is Sensitive
    assert other == value
    assert other.reveal() == [1, 2]
    assert repr(other) == repr(value)


def test_deepcopy_copies_the_content_and_copy_shares_it():
    value = Sensitive[list[int]]([1, 2])
    assert copy.deepcopy(value).reveal() is not value.reveal()
    assert copy.copy(value).reveal() is value.reveal()


def test_model_copy_deepcopy_and_pickle_keep_the_wrapper():
    customer = make_customer(email="ann@example.com", age=9)
    for again in (
        customer.model_copy(),
        customer.model_copy(deep=True),
        copy.deepcopy(customer),
        pickle.loads(pickle.dumps(customer)),
    ):
        assert again.email.reveal() == "ann@example.com"
        assert again.age is not None
        assert again.age.reveal() == 9
        assert "ann@example.com" not in repr(again)


# only Sensitive[T] marks a field ---------------------------------------------


def test_only_the_sensitive_wrapper_is_reported():
    assert set(sensitive_fields(MixedSecretsRecord)) == {"email"}


def test_a_secret_inside_a_nested_model_is_not_reported_the_wrapper_is():
    assert set(sensitive_fields(OuterSecretRecord)) == {"inner.pin"}


def _secret_type_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
    return names & {"SecretStr", "SecretBytes"}


def test_no_code_of_beanie_decides_sensitivity_by_a_pydantic_secret_type():
    writes_or_names = {
        "_odm/utils/encoder.py",
        "platform/introspection/_description.py",
    }
    package_root = REPOSITORY / "beanie"
    found: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        rel = path.relative_to(package_root).as_posix()
        if rel in writes_or_names:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _secret_type_names(tree):
            found.append(rel)
    assert found == []


def test_the_sensitive_page_says_that_secretstr_is_plain_and_sensitive_hides():
    docs_root = REPOSITORY / "docs"
    sensitive_doc = (docs_root / "odm" / "sensitive.md").read_text(
        encoding="utf-8"
    )
    migrating_doc = (docs_root / "project" / "migrating-from-2x.md").read_text(
        encoding="utf-8"
    )
    assert (
        "To protect a value inside the object, use `Sensitive[T]`"
        in sensitive_doc
    )
    assert "## Only `Sensitive[T]` marks a field" in sensitive_doc
    assert (
        "A `SecretStr` or `SecretBytes` field is a plain type of pydantic"
        in sensitive_doc
    )
    assert "Beanie does nothing more with it" in sensitive_doc
    assert "`SecretStr` counts as `Sensitive`" not in migrating_doc


def test_pydantic_masks_a_secretstr_as_the_page_says():
    login = LoginRecord(name="ann", password=SecretStr("hunter2"))
    assert "hunter2" not in repr(login)
    assert "hunter2" not in login.model_dump_json()
    assert login.password.get_secret_value() == "hunter2"


# SecretStr in a Document -----------------------------------------------------


def test_secretstr_document_repr_str_and_dumps_use_pydantic_mask():
    login = LoginAccount(name="ann", password=SecretStr("hunter2"))
    for text in (repr(login), str(login), f"{login}"):
        assert "hunter2" not in text
        assert PYDANTIC_MASK in text
    assert str(login.password) == PYDANTIC_MASK
    assert "hunter2" not in repr(login.password)
    assert login.password.get_secret_value() == "hunter2"

    dumped = login.model_dump()
    assert isinstance(dumped["password"], SecretStr)
    assert "hunter2" not in repr(dumped)

    assert json.loads(login.model_dump_json())["password"] == PYDANTIC_MASK
    assert login.model_dump(mode="json")["password"] == PYDANTIC_MASK


async def test_secretstr_in_document_stores_plain_value_in_database():
    async with init(LoginAccount):
        await LoginAccount(name="ann", password=SecretStr("hunter2")).insert()
        stored = await LoginAccount.get_pymongo_collection().find_one(
            {"name": "ann"}
        )
        assert stored is not None
        assert stored["password"] == "hunter2"
        again = await LoginAccount.find_one(LoginAccount.name == "ann")
        assert again is not None
        assert isinstance(again.password, SecretStr)
        assert again.password.get_secret_value() == "hunter2"


# Sensitive inside Any, dict, list, object ------------------------------------


def test_the_json_dump_masks_a_wrapper_in_any_dict_list_and_object():
    dumped = make_loose().model_dump_json()
    for secret in ("secret-one", "secret-two", "secret-three", "7"):
        assert secret not in dumped
    assert json.loads(dumped) == {
        "anything": MASK,
        "mapping": {"token": MASK, "plain": "visible"},
        "listing": [MASK, 8],
        "thing": MASK,
    }


def test_the_json_mode_python_dump_masks_too():
    dumped = make_loose().model_dump(mode="json")
    assert dumped["anything"] == MASK
    assert dumped["mapping"] == {"token": MASK, "plain": "visible"}
    assert dumped["listing"] == [MASK, 8]
    assert dumped["thing"] == MASK


def test_the_python_dump_keeps_the_wrapper_with_its_masked_repr():
    dumped = make_loose().model_dump()
    assert isinstance(dumped["anything"], Sensitive)
    assert dumped["anything"].reveal() == "secret-one"
    assert "secret-one" not in repr(dumped)


def test_a_plain_value_in_any_is_written_as_it_is():
    loose = LooseContainer(anything="ann@example.com")
    assert loose.model_dump_json() == (
        '{"anything":"ann@example.com","mapping":{},"listing":[],"thing":null}'
    )


def test_a_type_adapter_of_any_masks_a_wrapper_too():
    adapter = TypeAdapter(Any)
    assert adapter.dump_json(Sensitive("secret")) == b'"[redacted]"'
    assert adapter.dump_json({"item": [Sensitive("secret")]}) == (
        b'{"item":["[redacted]"]}'
    )


async def test_a_free_form_field_masks_a_wrapper_and_the_database_holds_it_plain():
    async with init(AuditEvent):
        event = AuditEvent(
            name="signup",
            payload={"email": Sensitive("ann@example.com"), "plan": "pro"},
        )
        assert "ann@example.com" not in event.model_dump_json()
        await event.insert()
        stored = await AuditEvent.get_pymongo_collection().find_one(
            {"name": "signup"}
        )
        assert stored is not None
        assert stored["payload"] == {"email": "ann@example.com", "plan": "pro"}
        again = await AuditEvent.find_one(AuditEvent.name == "signup")
        assert again is not None
        assert again.payload["email"] == "ann@example.com"
        assert "ann@example.com" in again.model_dump_json()
