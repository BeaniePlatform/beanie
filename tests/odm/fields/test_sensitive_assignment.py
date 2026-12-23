"""docs/odm/sensitive.md: assigning a plain value to a `Sensitive[T]` field on a
`Document` wraps it as at creation; existing `Sensitive` values, `None`,
non-sensitive fields, nested `BaseModel` fields, and plain database storage
behave cleanly."""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from beanie import Document
from beanie._odm.fields.sensitive_value import Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature


class NestedSecretPart(BaseModel):
    secret: Sensitive[str]


class MemberProfile(Document):
    name: str = ""
    email: Sensitive[str]
    tags: Sensitive[list[str]] | None = None
    nested: NestedSecretPart | None = None


def make_profile() -> MemberProfile:
    return MemberProfile.model_validate(
        {"email": "ann@example.com", "name": "ann"}
    )


def test_a_plain_value_is_wrapped_when_assigned():
    profile = make_profile()

    raw_email: Any = "bob@example.com"
    profile.email = raw_email

    assert isinstance(profile.email, Sensitive)
    assert profile.email.reveal() == "bob@example.com"
    assert "bob@example.com" not in repr(profile)


def test_a_compound_type_is_wrapped_when_assigned():
    profile = make_profile()

    raw_tags: Any = ["alpha", "beta"]
    profile.tags = raw_tags

    assert isinstance(profile.tags, Sensitive)
    assert profile.tags.reveal() == ["alpha", "beta"]


def test_a_value_of_the_wrong_type_is_refused_without_echoing_the_value():
    profile = make_profile()

    bad_value: Any = ["secret-list-item"]
    with pytest.raises(ValidationError) as caught:
        profile.email = bad_value

    error_text = str(caught.value)
    assert (
        "not a valid value (string_type) [type=sensitive_invalid, "
        "input_value='[redacted]', input_type=str]"
    ) in error_text
    assert "secret-list-item" not in error_text
    assert "secret-list-item" not in caught.value.json()
    assert profile.email.reveal() == "ann@example.com"


def test_none_is_kept_for_an_optional_sensitive_field():
    profile = make_profile()
    profile.tags = Sensitive[list[str]](["alpha"])

    profile.tags = None

    assert profile.tags is None


def test_a_value_that_is_already_sensitive_is_kept_as_it_is():
    profile = make_profile()
    wrapped = Sensitive[str]("bob@example.com")

    profile.email = wrapped

    assert profile.email is wrapped


def test_a_field_that_is_not_sensitive_is_not_touched():
    profile = make_profile()

    profile.name = "bob"

    assert profile.name == "bob"
    assert type(profile.name) is str


def test_a_sensitive_field_inside_a_nested_model_is_not_wrapped():
    profile = make_profile()
    profile.nested = NestedSecretPart.model_validate({"secret": "initial"})

    raw_secret: Any = "updated"
    profile.nested.secret = raw_secret

    assert profile.nested.secret == "updated"
    assert type(profile.nested.secret) is str


async def test_a_value_given_as_sensitive_is_stored_plain_and_read_back():
    async with init(MemberProfile):
        profile = make_profile()
        await profile.insert()

        profile.email = Sensitive[str]("updated@example.com")
        await profile.save()

        stored = await MemberProfile.get_pymongo_collection().find_one(
            {"_id": profile.id}
        )
        assert stored is not None
        assert stored["email"] == "updated@example.com"
        again = await MemberProfile.get(profile.id)
        assert again is not None
        assert isinstance(again.email, Sensitive)
        assert again.email.reveal() == "updated@example.com"
