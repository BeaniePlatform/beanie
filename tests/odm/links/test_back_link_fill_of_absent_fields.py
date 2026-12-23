"""The filling of back link fields that a built document does not name."""

from types import SimpleNamespace

import pytest
from pydantic import Field, ValidationError

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Source(Document):
    link: Link["Target"] | None = None
    links: list[Link["Target"]] = Field(default_factory=list)


class Target(Document):
    name: str = "b"
    direct: BackLink[Source] = Field(
        json_schema_extra={"original_field": "link"}
    )
    opt_direct: BackLink[Source] | None = Field(
        json_schema_extra={"original_field": "link"}
    )
    many: list[BackLink[Source]] = Field(
        json_schema_extra={"original_field": "links"}
    )
    opt_many: list[BackLink[Source]] | None = Field(
        json_schema_extra={"original_field": "links"}
    )
    kept: list[BackLink[Source]] = Field(
        default_factory=list, json_schema_extra={"original_field": "links"}
    )
    own_default: list[BackLink[Source]] | None = Field(
        default_factory=list, json_schema_extra={"original_field": "links"}
    )


class AliasedTarget(Document):
    name: str = "a"
    aliased: BackLink[Source] = Field(
        alias="aliasedKey", json_schema_extra={"original_field": "link"}
    )


class NotInitialised(Document):
    name: str = "x"
    direct: BackLink[Source] = Field(
        json_schema_extra={"original_field": "link"}
    )


@pytest.fixture
async def database():
    async with init(Source, Target, skip_search_indexes=True) as database:
        yield database


@pytest.fixture
async def database_with_alias():
    async with init(
        Source, Target, AliasedTarget, skip_search_indexes=True
    ) as database:
        yield database


def empty_back_link(value, target):
    return isinstance(value, BackLink) and value.document_class is target


def one_placeholder(value):
    return (
        isinstance(value, list)
        and len(value) == 1
        and empty_back_link(value[0], Source)
    )


def test_absent_back_link_fields_get_the_value_of_an_unset_field(database):
    back = Target(name="x")
    assert empty_back_link(back.direct, Source)
    assert back.opt_direct is None
    assert one_placeholder(back.opt_many)
    assert one_placeholder(back.many)
    assert back.kept == []


def test_a_named_none_stays_none_for_an_optional_field(database):
    back = Target(name="x", opt_direct=None, opt_many=None)
    assert back.opt_direct is None
    assert back.opt_many is None
    # a required single back link becomes an empty one through the check
    required = Target(name="x", direct=None)
    assert empty_back_link(required.direct, Source)


def test_a_value_under_the_alias_wins_over_the_filled_value(
    database_with_alias,
):
    given = AliasedTarget(name="x", aliasedKey={"link": None})
    assert isinstance(given.aliased, Source)
    # by its Python name the field is a name like any other
    named = AliasedTarget(name="x", aliased={"link": None})
    assert isinstance(named.aliased, Source)


def test_a_given_value_is_not_replaced(database):
    back = Target(name="x", many=[], opt_direct=None)
    assert back.many == []
    given = Target.model_validate({"name": "n", "many": [{"link": None}]})
    assert isinstance(given.many[0], Source)


def test_a_field_with_its_own_default_keeps_it(database):
    # an optional list would be None when filled; its own default is []
    assert Target(name="x").own_default == []
    assert Target(name="x").kept == []
    assert not Target.model_fields["own_default"].is_required()


def test_model_validate_fills_too(database):
    back = Target.model_validate({"name": "from a dict"})
    assert empty_back_link(back.direct, Source)
    assert back.opt_direct is None
    assert one_placeholder(back.opt_many)
    assert one_placeholder(back.many)
    assert back.name == "from a dict"


async def test_a_row_read_from_the_database_has_the_same_values(database):
    stored = await Target(name="stored").insert()
    loaded = await Target.get(stored.id)
    assert loaded.name == "stored"
    assert empty_back_link(loaded.direct, Source)
    assert loaded.opt_direct is None
    assert one_placeholder(loaded.opt_many)
    assert one_placeholder(loaded.many)


def test_link_kinds_that_are_not_back_kinds_are_never_filled(database):
    fwd = Source()
    assert fwd.link is None
    assert fwd.links == []


def test_json_gets_the_same_values_as_a_dict(database):
    parsed = Target.model_validate_json('{"name": "j"}')
    assert empty_back_link(parsed.direct, Source)
    assert parsed.opt_direct is None
    assert one_placeholder(parsed.opt_many)
    assert one_placeholder(parsed.many)
    from_dict = Target.model_validate({"name": "j"})
    assert type(parsed.direct) is type(from_dict.direct)


def test_before_init_nothing_is_filled(database):
    with pytest.raises(ValidationError):
        NotInitialised(name="x")


def test_the_dict_of_the_caller_is_not_changed(database):
    given = {"name": "x"}
    Target.model_validate(given)
    assert given == {"name": "x"}
    full = {
        "name": "x",
        "direct": None,
        "opt_direct": None,
        "many": [],
        "opt_many": None,
    }
    before = dict(full)
    Target.model_validate(full)
    assert full == before
    plain = {"link": None}
    Source.model_validate(plain)
    assert plain == {"link": None}


@pytest.mark.parametrize("bad", [None, [1], "text", 5])
def test_an_input_that_is_not_a_mapping_gets_the_error_of_pydantic(
    database, bad
):
    with pytest.raises(ValidationError):
        Target.model_validate(bad)


def test_an_instance_an_object_and_a_json_string_still_work(database):
    original = Target(name="x")
    assert Target.model_validate(original) is original
    holder = SimpleNamespace(
        name="from an object",
        direct=None,
        opt_direct=None,
        many=[],
        opt_many=None,
    )
    read = Target.model_validate(holder, from_attributes=True)
    assert read.name == "from an object"
    parsed = Target.model_validate_json(
        '{"name": "j", "direct": {"collection": "Source"}}'
    )
    assert parsed.name == "j"
    assert one_placeholder(parsed.many)
