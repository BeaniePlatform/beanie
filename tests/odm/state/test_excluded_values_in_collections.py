"""A write keeps the in-memory value of a `Field(exclude=True)` field wherever
it sits: in an item of a list, in a value of a dict, in a frozen nested model,
in a nested model, at the top. The row has no such value, so a reload (and
`refresh()`) gives the default, but the object a write was called on is not
changed by it."""

from collections import OrderedDict, defaultdict
from typing import Any, NamedTuple

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass
from pydantic_core import PydanticSerializationError

from beanie import Document
from beanie.exceptions import ModelError
from beanie.operators import Push, Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Tag(BaseModel):
    label: str = "tag"
    hidden: str = Field(default="d", exclude=True)


class Pin(BaseModel, frozen=True):
    label: str = "pin"
    hidden: str = Field(default="d", exclude=True)


class Wrapper(BaseModel):
    label: str = "wrapper"
    tags: list[Tag] = []


class Shelf(Document):
    size: int = 0
    secret: str = Field(default="d", exclude=True)
    tags: list[Tag] = []
    by_name: dict[str, Tag] = {}
    wrappers: list[Wrapper] = []
    pin: Pin = Pin()
    pins: list[Pin] = []
    inner: Tag = Tag()
    row: tuple[Tag, ...] = ()

    class Settings:
        use_state_management = True


class ValidatedShelf(Document):
    size: int = 0
    secret: str = Field(default="d", exclude=True)
    tags: list[Tag] = []
    by_name: dict[str, Tag] = {}
    wrappers: list[Wrapper] = []
    pin: Pin = Pin()
    pins: list[Pin] = []
    inner: Tag = Tag()
    row: tuple[Tag, ...] = ()

    class Settings:
        validate_on_save = True
        use_state_management = True


@pytest.fixture
async def database():
    async with init(Shelf, ValidatedShelf) as database:
        yield database


def filled(model):
    return model(
        size=1,
        secret="mine",
        tags=[Tag(hidden="mine"), Tag(label="two", hidden="mine two")],
        by_name={"a": Tag(hidden="mine a"), "b": Tag(hidden="mine b")},
        wrappers=[Wrapper(tags=[Tag(hidden="deep")])],
        pin=Pin(hidden="mine pin"),
        pins=[Pin(hidden="mine pin one")],
        inner=Tag(hidden="mine inner"),
        row=(Tag(hidden="mine row"), Tag(label="end", hidden="mine end")),
    )


def assert_kept(shelf):
    assert shelf.secret == "mine"
    assert [t.hidden for t in shelf.tags] == ["mine", "mine two"]
    assert {k: t.hidden for k, t in shelf.by_name.items()} == {
        "a": "mine a",
        "b": "mine b",
    }
    assert shelf.wrappers[0].tags[0].hidden == "deep"
    assert shelf.pin.hidden == "mine pin"
    assert [p.hidden for p in shelf.pins] == ["mine pin one"]
    assert shelf.inner.hidden == "mine inner"
    assert [t.hidden for t in shelf.row] == ["mine row", "mine end"]
    assert isinstance(shelf.row, tuple)


async def insert(shelf):
    await shelf.insert()


async def insert_many(shelf):
    await type(shelf).insert_many([shelf])


async def save_that_inserts(shelf):
    await shelf.save()


async def save(shelf):
    shelf.size = 2
    await shelf.save()


async def replace(shelf):
    shelf.size = 2
    await shelf.replace()


async def replace_many(shelf):
    shelf.size = 2
    await type(shelf).replace_many([shelf])


async def save_changes(shelf):
    shelf.size = 2
    await shelf.save_changes()


async def update(shelf):
    await shelf.update(Set({type(shelf).size: 2}))


STORING = [insert, insert_many, save_that_inserts]
REWRITING = [save, replace, replace_many, save_changes, update]


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
@pytest.mark.parametrize("write", STORING)
async def test_a_first_write_keeps_the_excluded_values(database, model, write):
    shelf = filled(model)

    await write(shelf)

    assert_kept(shelf)


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
@pytest.mark.parametrize("write", REWRITING)
async def test_a_write_of_a_stored_document_keeps_the_excluded_values(
    database, model, write
):
    shelf = filled(model)
    await shelf.insert()

    await write(shelf)

    assert_kept(shelf)
    assert shelf.size == 2


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
async def test_the_row_has_none_of_them_and_refresh_loses_them(
    database, model
):
    shelf = filled(model)
    await shelf.insert()
    shelf.size = 2
    await shelf.save_changes()

    await shelf.refresh()

    assert shelf.size == 2
    assert shelf.secret == "d"
    assert [t.hidden for t in shelf.tags] == ["d", "d"]
    assert [t.hidden for t in shelf.by_name.values()] == ["d", "d"]
    assert shelf.wrappers[0].tags[0].hidden == "d"
    assert shelf.pin.hidden == "d"
    assert shelf.pins[0].hidden == "d"
    assert shelf.inner.hidden == "d"
    assert [t.hidden for t in shelf.row] == ["d", "d"]


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
async def test_update_keeps_an_excluded_value_changed_locally(database, model):
    shelf = filled(model)
    await shelf.insert()
    shelf.secret = "edited"
    shelf.inner.hidden = "edited inner"
    shelf.tags[1].hidden = "edited item"
    shelf.by_name["b"].hidden = "edited value"
    assert shelf.beanie_state.is_changed is False

    await shelf.update(Set({model.size: 5}))

    assert shelf.size == 5
    assert shelf.secret == "edited"
    assert shelf.inner.hidden == "edited inner"
    assert [t.hidden for t in shelf.tags] == ["mine", "edited item"]
    assert shelf.by_name["b"].hidden == "edited value"


async def test_save_changes_keeps_an_item_that_was_edited_next_to_its_secret(
    database,
):
    shelf = filled(Shelf)
    await shelf.insert()
    shelf.tags[0].label = "renamed"

    await shelf.save_changes()

    assert shelf.tags[0].label == "renamed"
    assert shelf.tags[0].hidden == "mine"
    assert (await Shelf.get(shelf.id)).tags[0].label == "renamed"


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
async def test_update_keeps_the_excluded_values_of_the_items_it_did_not_touch(
    database, model
):
    shelf = filled(model)
    await shelf.insert()

    await shelf.update(Push({model.tags: {"label": "pushed"}}))

    assert [t.label for t in shelf.tags] == ["tag", "two", "pushed"]
    assert [t.hidden for t in shelf.tags] == ["mine", "mine two", "d"]


class Bins(Document):
    size: int = 0
    counts: defaultdict[str, int] = defaultdict(int)
    ordered: OrderedDict[str, int] = OrderedDict()
    tags_by_name: OrderedDict[str, Tag] = OrderedDict()

    class Settings:
        use_state_management = True


class ValidatedBins(Document):
    size: int = 0
    counts: defaultdict[str, int] = defaultdict(int)
    ordered: OrderedDict[str, int] = OrderedDict()
    tags_by_name: OrderedDict[str, Tag] = OrderedDict()

    class Settings:
        validate_on_save = True
        use_state_management = True


@pytest.fixture
async def bins_database():
    async with init(Bins, ValidatedBins) as database:
        yield database


def bins(model):
    return model(
        size=1,
        counts=defaultdict(int, {"x": 1}),
        ordered=OrderedDict([("z", 1), ("a", 2)]),
        tags_by_name=OrderedDict([("t", Tag(hidden="mine"))]),
    )


@pytest.mark.parametrize("model", [Bins, ValidatedBins])
@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_write_keeps_the_type_of_a_dict_field(
    bins_database, model, write
):
    document = bins(model)
    if write in REWRITING:
        await document.insert()

    await write(document)

    assert type(document.counts) is defaultdict
    assert document.counts.default_factory is int
    assert document.counts["missing"] == 0
    assert type(document.ordered) is OrderedDict
    assert list(document.ordered) == ["z", "a"]
    assert type(document.tags_by_name) is OrderedDict
    assert document.tags_by_name["t"].hidden == "mine"


@pytest.mark.parametrize("model", [Shelf, ValidatedShelf])
async def test_a_dict_that_gains_a_key_in_the_database_keeps_the_old_values(
    database, model
):
    shelf = filled(model)
    await shelf.insert()

    await shelf.update(Set({"by_name.c": {"label": "new"}}))

    assert {k: t.hidden for k, t in shelf.by_name.items()} == {
        "a": "mine a",
        "b": "mine b",
        "c": "d",
    }
    assert shelf.by_name["c"].label == "new"


class Plain(BaseModel, frozen=True):
    label: str = "plain"


class Pinned(Document):
    size: int = 0
    pin_set: frozenset[Pin] | None = None

    class Settings:
        use_state_management = True


class ValidatedPinned(Document):
    size: int = 0
    pin_set: frozenset[Pin] | None = None
    plain_set: set[Plain] = set()
    inner: Tag = Tag()

    class Settings:
        validate_on_save = True
        use_state_management = True


@pytest.fixture
async def pinned_database():
    async with init(Pinned, ValidatedPinned) as database:
        yield database


@pytest.mark.parametrize("model", [Pinned, ValidatedPinned])
@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_write_keeps_the_excluded_values_of_the_items_of_a_set(
    pinned_database, write, model
):
    pinned = model(
        size=1,
        pin_set=frozenset({Pin(label="a", hidden="mine a"), Pin(label="b")}),
    )
    if write in REWRITING:
        await pinned.insert()

    await write(pinned)

    assert isinstance(pinned.pin_set, frozenset)
    assert {p.label: p.hidden for p in pinned.pin_set} == {
        "a": "mine a",
        "b": "d",
    }


class Badge(BaseModel):
    label: str = "badge"
    secret: str = Field(default="d", exclude=True)


class GoldBadge(Badge):
    carats: int = 18


class Wallet(Document):
    size: int = 0
    badges: list[Badge] = []

    class Settings:
        use_state_management = True


@pytest.fixture
async def wallet_database():
    async with init(Wallet) as database:
        yield database


@pytest.mark.parametrize("write", [save_changes, update])
async def test_an_item_of_a_subclass_keeps_the_excluded_value_of_its_base(
    wallet_database, write
):
    wallet = Wallet(badges=[GoldBadge(secret="mine", carats=24)])
    await wallet.insert()

    await write(wallet)

    assert [b.label for b in wallet.badges] == ["badge"]
    assert wallet.badges[0].secret == "mine"


class Roster(Document):
    size: int = 0
    row: tuple[Tag, ...] = ()
    pin_set: frozenset[Pin] = frozenset()

    class Settings:
        use_state_management = True


@pytest.fixture
async def roster_database():
    async with init(Roster) as database:
        yield database


async def test_a_tuple_and_a_set_that_gain_an_item_in_the_database_keep_the_old_values(
    roster_database,
):
    roster = Roster(
        row=(Tag(hidden="mine row"),),
        pin_set=frozenset({Pin(label="a", hidden="mine a")}),
    )
    await roster.insert()

    await roster.update(
        Push({Roster.row: {"label": "second"}}),
        Push({Roster.pin_set: {"label": "b"}}),
    )

    assert isinstance(roster.row, tuple)
    assert [(t.label, t.hidden) for t in roster.row] == [
        ("tag", "mine row"),
        ("second", "d"),
    ]
    assert isinstance(roster.pin_set, frozenset)
    assert {p.label: p.hidden for p in roster.pin_set} == {
        "a": "mine a",
        "b": "d",
    }


class Couple(NamedTuple):
    first: Tag
    second: Tag


class Duo(Document):
    size: int = 0
    couple: Couple = Couple(Tag(), Tag())

    class Settings:
        use_state_management = True


@pytest.fixture
async def duo_database():
    async with init(Duo) as database:
        yield database


async def test_a_named_tuple_keeps_its_type_and_the_excluded_values(
    duo_database,
):
    duo = Duo(couple=Couple(Tag(hidden="one"), Tag(hidden="two")))
    await duo.insert()
    duo.size = 3

    await duo.save_changes()

    assert type(duo.couple) is Couple
    assert [t.hidden for t in duo.couple] == ["one", "two"]


@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_set_of_frozen_models_without_excluded_fields_is_written_with_validate_on_save(
    pinned_database, write
):
    pinned = ValidatedPinned(
        size=1, plain_set={Plain(label="one"), Plain(label="two")}
    )
    if write in REWRITING:
        await pinned.insert()

    await write(pinned)

    assert {p.label for p in pinned.plain_set} == {"one", "two"}
    stored = await ValidatedPinned.get(pinned.id)
    assert {p.label for p in stored.plain_set} == {"one", "two"}


dumps: list[str] = []


class Counted(BaseModel, frozen=True):
    label: str
    hidden: str = Field(default="d", exclude=True)

    @field_serializer("label")
    def count_the_dump(self, label: str) -> str:
        dumps.append(label)
        return label


class Crowd(Document):
    size: int = 0
    members: frozenset[Counted] = frozenset()

    class Settings:
        use_state_management = True


async def test_the_members_of_a_big_set_are_paired_in_linear_time():
    count = 400
    async with init(Crowd):
        crowd = Crowd(
            members=frozenset(
                Counted(label=str(n), hidden=f"mine {n}") for n in range(count)
            )
        )
        await crowd.insert()
        dumps.clear()

        await crowd.update(Set({Crowd.size: 1}))

        assert {m.label: m.hidden for m in crowd.members} == {
            str(n): f"mine {n}" for n in range(count)
        }
        # pairing dumps each member once on each side (a pairing of every
        # member with every member would dump about count * count times)
        assert len(dumps) < 20 * count


async def test_a_nested_model_is_still_validated_next_to_a_set_of_models(
    pinned_database,
):
    pinned = ValidatedPinned(plain_set={Plain(label="one")})
    pinned.inner.label = 5

    with pytest.raises(ValidationError):
        await pinned.insert()


class Strict(Document):
    size: int = 0
    code: str = "ok"

    @field_serializer("code")
    def refuse(self, code: str) -> str:
        raise ValueError("this serializer always fails")

    class Settings:
        validate_on_save = True


@pytest.mark.parametrize("write", [insert, save_that_inserts, save, replace])
async def test_an_error_of_a_field_serializer_is_raised_under_validate_on_save(
    write,
):
    async with init(Strict):
        strict = Strict()
        if write in (save, replace):
            # the row must exist before it is replaced
            await Strict.get_pymongo_collection().insert_one(
                {"_id": strict.id, "size": 0, "code": "ok"}
            )

        with pytest.raises(PydanticSerializationError):
            await write(strict)


class Numbers(Document):
    numbers: set[int] = set()
    pin_set: frozenset[Pin] = frozenset()

    class Settings:
        validate_on_save = True


async def test_a_set_of_plain_values_is_still_validated_next_to_a_set_of_models():
    async with init(Numbers):
        numbers = Numbers(pin_set=frozenset({Pin(label="a")}))
        numbers.numbers.add("not a number")

        with pytest.raises(ValidationError):
            await numbers.insert()


class Leaf(BaseModel, frozen=True):
    label: str = "leaf"
    hidden: str = Field(default="d", exclude=True)


class Holder(BaseModel, frozen=True):
    name: str = "holder"
    hidden: str = Field(default="d", exclude=True)
    leaves: frozenset[Leaf] = frozenset()


class Cabinet(Document):
    size: int = 0
    holders: frozenset[Holder] = frozenset()
    row: tuple[Pin, ...] = ()

    class Settings:
        use_state_management = True


@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_member_that_holds_a_set_of_models_keeps_its_excluded_values(
    write,
):
    async with init(Cabinet):
        cabinet = Cabinet(
            holders=frozenset(
                Holder(
                    name=f"h{n}",
                    hidden=f"mine h{n}",
                    leaves=frozenset(
                        Leaf(label=f"l{m}", hidden=f"mine l{n}{m}")
                        for m in range(4)
                    ),
                )
                for n in range(6)
            ),
            row=(Pin(label="a", hidden="mine a"), Pin(label="b")),
        )
        if write in REWRITING:
            await cabinet.insert()

        await write(cabinet)

        assert {h.name: h.hidden for h in cabinet.holders} == {
            f"h{n}": f"mine h{n}" for n in range(6)
        }
        assert {
            (h.name, leaf.label): leaf.hidden
            for h in cabinet.holders
            for leaf in h.leaves
        } == {
            (f"h{n}", f"l{m}"): f"mine l{n}{m}"
            for n in range(6)
            for m in range(4)
        }
        assert [p.hidden for p in cabinet.row] == ["mine a", "d"]


class Carrier(BaseModel):
    n: int = 0
    pins: frozenset[Pin] = frozenset()
    nums: set[int] = set()


class Plate(Document):
    carrier: Carrier = Field(
        default_factory=lambda: Carrier(pins=frozenset({Pin()}))
    )
    carriers: list[Carrier] = Field(
        default_factory=lambda: [Carrier(), Carrier(pins=frozenset({Pin()}))]
    )
    by: dict[str, Carrier] = Field(
        default_factory=lambda: {"a": Carrier(pins=frozenset({Pin()}))}
    )
    pair: tuple[Carrier, Tag] = Field(
        default_factory=lambda: (Carrier(pins=frozenset({Pin()})), Tag())
    )
    deep: list[dict[str, list[Carrier]]] = Field(
        default_factory=lambda: [{"k": [Carrier(pins=frozenset({Pin()}))]}]
    )
    sets: list[frozenset[Pin]] = Field(
        default_factory=lambda: [frozenset({Pin()})]
    )
    named: dict[str, frozenset[Pin]] = Field(
        default_factory=lambda: {"a": frozenset({Pin()})}
    )

    class Settings:
        validate_on_save = True


CARRIERS = {
    "field": lambda plate: plate.carrier,
    "list item": lambda plate: plate.carriers[1],
    "dict value": lambda plate: plate.by["a"],
    "tuple item": lambda plate: plate.pair[0],
    "list of dicts of lists": lambda plate: plate.deep[0]["k"][0],
}


@pytest.fixture
async def plate_database():
    async with init(Plate) as database:
        yield database


@pytest.mark.parametrize("shape", CARRIERS)
async def test_a_bad_value_next_to_a_set_of_models_is_a_validation_error(
    plate_database, shape
):
    plate = Plate()
    CARRIERS[shape](plate).n = "x"

    with pytest.raises(ValidationError):
        await plate.insert()


@pytest.mark.parametrize("shape", CARRIERS)
async def test_a_value_next_to_a_set_of_models_is_coerced(
    plate_database, shape
):
    plate = Plate()
    CARRIERS[shape](plate).n = "5"

    await plate.insert()

    assert CARRIERS[shape](plate).n == 5
    assert {p.label for p in CARRIERS[shape](plate).pins} == {"pin"}
    stored = await Plate.get(plate.id)
    assert {p.label for p in CARRIERS[shape](stored).pins} == {"pin"}


@pytest.mark.parametrize("shape", CARRIERS)
async def test_a_set_of_plain_values_next_to_a_set_of_models_is_validated(
    plate_database, shape
):
    plate = Plate()
    CARRIERS[shape](plate).nums.add("x")

    with pytest.raises(ValidationError):
        await plate.insert()


async def test_a_sibling_of_a_carrier_in_a_tuple_is_validated(plate_database):
    plate = Plate()
    plate.pair[1].label = 5

    with pytest.raises(ValidationError):
        await plate.insert()


async def test_a_set_that_is_a_value_of_a_dict_is_kept(plate_database):
    plate = Plate(named={"a": frozenset({Pin(label="a", hidden="mine")})})

    await plate.insert()

    assert [(p.label, p.hidden) for p in plate.named["a"]] == [("a", "mine")]


async def test_a_set_that_is_an_item_of_a_list_keeps_its_place(plate_database):
    plate = Plate(
        sets=[frozenset({Pin(label="a", hidden="mine")}), frozenset()]
    )

    await plate.insert()

    assert [
        [(p.label, p.hidden) for p in members] for members in plate.sets
    ] == [
        [("a", "mine")],
        [],
    ]


class Gallery(Document):
    rows: frozenset[tuple[Pin, ...]] = frozenset()

    class Settings:
        validate_on_save = True


async def test_a_set_of_tuples_of_models_is_written_with_validate_on_save():
    async with init(Gallery):
        gallery = Gallery(rows=frozenset({(Pin(label="a", hidden="mine"),)}))

        await gallery.insert()

        assert [[p.hidden for p in row] for row in gallery.rows] == [["mine"]]
        stored = await Gallery.get(gallery.id)
        assert [[p.label for p in row] for row in stored.rows] == [["a"]]


class Left(BaseModel, frozen=True):
    label: str = "x"
    hidden: str = Field(default="d", exclude=True)


class Right(BaseModel, frozen=True):
    label: str = "x"
    hidden: str = Field(default="d", exclude=True)


class Free(BaseModel, frozen=True, extra="allow"):
    label: str = "x"
    hidden: str = Field(default="d", exclude=True)


class Lower(BaseModel, frozen=True):
    label: str
    hidden: str = Field(default="d", exclude=True)

    @field_serializer("label")
    def lower(self, label: str) -> str:
        return label.lower()


class Group(BaseModel, frozen=True):
    name: str = "g"
    hidden: str = Field(default="d", exclude=True)
    mixed: tuple[frozenset[Leaf], ...] = ()
    sets: frozenset[frozenset[Leaf]] = frozenset()
    row: tuple[Leaf, ...] = ()
    inner: Leaf = Leaf()


class Bag(Document):
    size: int = 0
    kinds: frozenset[Left | Right] = frozenset()
    frees: frozenset[Free] = frozenset()
    lowers: frozenset[Lower] = frozenset()
    groups: frozenset[Group] = frozenset()

    class Settings:
        use_state_management = True


class ValidatedBag(Bag):
    class Settings:
        validate_on_save = True
        use_state_management = True


@pytest.fixture
async def bag_database():
    async with init(Bag, ValidatedBag) as database:
        yield database


@pytest.mark.parametrize("model", [Bag, ValidatedBag])
# a reload reads the two equal rows as one class, so only the writes that do
# not reload
@pytest.mark.parametrize("write", STORING + [save, replace, replace_many])
async def test_two_classes_with_equal_fields_are_not_partners(
    bag_database, write, model
):
    bag = model(
        kinds=frozenset({Left(hidden="mine left"), Right(hidden="mine right")})
    )
    if write in REWRITING:
        await bag.insert()

    await write(bag)

    assert {type(k).__name__: k.hidden for k in bag.kinds} == {
        "Left": "mine left",
        "Right": "mine right",
    }


@pytest.mark.parametrize("model", [Bag, ValidatedBag])
@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_two_members_that_differ_only_in_an_extra_are_not_partners(
    bag_database, write, model
):
    bag = model(
        frees=frozenset(
            {
                Free(color="red", hidden="mine red"),
                Free(color="blue", hidden="mine blue"),
            }
        )
    )
    if write in REWRITING:
        await bag.insert()

    await write(bag)

    assert {f.color: f.hidden for f in bag.frees} == {
        "red": "mine red",
        "blue": "mine blue",
    }


@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_member_whose_serializer_changes_its_value_has_its_partner(
    bag_database, write
):
    bag = ValidatedBag(lowers=frozenset({Lower(label="ABC", hidden="mine")}))
    if write in REWRITING:
        await bag.insert()

    await write(bag)

    assert [m.hidden for m in bag.lowers] == ["mine"]


@pytest.mark.parametrize("model", [Bag, ValidatedBag])
@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_member_keeps_the_values_of_a_set_a_tuple_and_a_model_in_it(
    bag_database, write, model
):
    bag = model(
        groups=frozenset(
            Group(
                name=f"g{n}",
                hidden=f"mine g{n}",
                sets=frozenset(
                    {
                        frozenset({Leaf(label="a", hidden=f"a{n}")}),
                        frozenset({Leaf(label="b", hidden=f"b{n}")}),
                    }
                ),
                row=(Leaf(label="r", hidden=f"r{n}"),),
                mixed=(
                    frozenset(
                        Leaf(label=f"m{m}", hidden=f"m{n}{m}")
                        for m in range(6)
                    ),
                ),
                inner=Leaf(label="i", hidden=f"i{n}"),
            )
            for n in range(5)
        )
    )
    if write in REWRITING:
        await bag.insert()

    await write(bag)

    assert {g.name: g.hidden for g in bag.groups} == {
        f"g{n}": f"mine g{n}" for n in range(5)
    }
    for group in bag.groups:
        n = group.name[1:]
        assert group.row[0].hidden == f"r{n}"
        assert group.inner.hidden == f"i{n}"
        assert {leaf.label: leaf.hidden for leaf in group.mixed[0]} == {
            f"m{m}": f"m{n}{m}" for m in range(6)
        }
        assert {
            leaf.label: leaf.hidden for part in group.sets for leaf in part
        } == {"a": f"a{n}", "b": f"b{n}"}


class Aliased(BaseModel):
    pins: frozenset[Pin] = Field(default=frozenset(), serialization_alias="P")


@pydantic_dataclass(frozen=True)
class Spot:
    x: int = 0


@pydantic_dataclass
class Hold:
    pins: frozenset[Pin] = frozenset()
    n: int = 0


class Ext(BaseModel):
    model_config = ConfigDict(extra="allow")


class Unusual(Document):
    aliased: Aliased = Aliased()
    ext: Ext = Ext()

    class Settings:
        validate_on_save = True


@pydantic_dataclass
class Seeded:
    n: int
    pins: frozenset[Pin] = frozenset({Pin()})


class Dataclassy(Document):
    kind: type[Seeded] = Seeded
    spots: frozenset[Spot] = frozenset()
    hold: Hold = Hold()

    class Settings:
        validate_on_save = True


@pytest.fixture
async def unusual_database():
    async with init(Unusual, Dataclassy) as database:
        yield database


async def test_a_set_under_a_serialization_alias_keeps_its_members(
    unusual_database,
):
    unusual = Unusual(aliased=Aliased(pins=frozenset({Pin(label="a")})))

    await unusual.insert()

    assert [p.label for p in unusual.aliased.pins] == ["a"]
    stored = await Unusual.get(unusual.id)
    assert [p.label for p in stored.aliased.pins] == ["a"]


async def test_a_set_of_models_in_an_extra_field_is_written(unusual_database):
    unusual = Unusual(
        ext=Ext(a=1, s=frozenset({Pin(label="a", hidden="mine")}))
    )

    await unusual.insert()

    assert [(p.label, p.hidden) for p in unusual.ext.s] == [("a", "mine")]
    stored = await Unusual.get(unusual.id)
    assert stored.ext.a == 1


async def test_a_dataclass_that_holds_a_set_of_models_is_checked(
    unusual_database,
):
    dataclassy = Dataclassy(
        spots=frozenset({Spot(x=1)}),
        hold=Hold(pins=frozenset({Pin(label="a")}), n=1),
    )
    dataclassy.hold.n = "5"

    await dataclassy.validate_self()

    assert dataclassy.hold.n == 5
    dataclassy.hold.n = "x"
    with pytest.raises(ValidationError):
        await dataclassy.validate_self()


async def test_a_dataclass_class_as_a_value_is_not_walked(unusual_database):
    dataclassy = Dataclassy()

    await dataclassy.validate_self()

    assert dataclassy.kind is Seeded


async def test_a_dataclass_is_refused_by_the_encoder_with_validate_on_save_too(
    unusual_database,
):
    # Beanie writes no dataclass (with or without a set in it); the check does
    # not hide that error behind a serializer error
    with pytest.raises(ModelError):
        await Dataclassy(spots=frozenset({Spot(x=1)})).insert()


class Duo3(NamedTuple):
    carrier: Carrier
    tag: Tag


class Pairs(Document):
    duo: Duo3 | None = None

    class Settings:
        validate_on_save = True


async def test_a_named_tuple_that_holds_a_set_of_models_stays_a_named_tuple():
    async with init(Pairs):
        pairs = Pairs(duo=Duo3(Carrier(pins=frozenset({Pin()})), Tag()))

        await pairs.insert()

        assert type(pairs.duo) is Duo3
        assert [p.label for p in pairs.duo.carrier.pins] == ["pin"]


class Brief(BaseModel, frozen=True):
    label: str
    names: frozenset[str] = frozenset()
    parts: tuple[str, ...] = ()
    hidden: str = Field(default="d", exclude=True)

    @field_serializer("names", "parts")
    def first_one_only(self, values: Any) -> list[str]:
        return sorted(values)[:1]


class Loose(BaseModel, frozen=True, extra="allow"):
    label: str = "x"
    code: str = Field(default="c", serialization_alias="C")
    hidden: str = Field(default="d", exclude=True)


class Drawer(Document):
    size: int = 0
    briefs: frozenset[Brief] = frozenset()
    loose: frozenset[Loose] = frozenset()

    class Settings:
        validate_on_save = True
        use_state_management = True


@pytest.fixture
async def drawer_database():
    async with init(Drawer) as database:
        yield database


@pytest.mark.parametrize("write", STORING + REWRITING)
async def test_a_member_whose_serializer_gives_a_shorter_list_for_a_set_or_tuple_has_its_partner(
    drawer_database, write
):
    drawer = Drawer(
        briefs=frozenset(
            {
                Brief(
                    label="a",
                    names=frozenset({"x", "y"}),
                    parts=("p", "q"),
                    hidden="mine",
                )
            }
        )
    )
    if write in REWRITING:
        await drawer.insert()

    await write(drawer)

    assert [b.hidden for b in drawer.briefs] == ["mine"]


@pytest.mark.parametrize("write", STORING + REWRITING)
@pytest.mark.parametrize("extra", ["tags", "meta"])
async def test_members_that_differ_only_in_a_list_or_dict_extra_are_not_partners(
    drawer_database, write, extra
):
    values = {
        "tags": (["a", ["b"]], ["a", ["c"]]),
        "meta": ({"k": {"z": 1}}, {"k": {"z": 2}}),
    }
    one, two = values[extra]
    drawer = Drawer(
        loose=frozenset(
            {
                Loose(hidden="mine one", **{extra: one}),
                Loose(hidden="mine two", **{extra: two}),
            }
        )
    )
    if write in REWRITING:
        await drawer.insert()

    await write(drawer)

    assert sorted(m.hidden for m in drawer.loose) == ["mine one", "mine two"]


class Lacking(Document):
    a: int = 1
    b: str = "dflt"

    class Settings:
        validate_on_save = True


class Required(Document):
    a: int
    c: int

    class Settings:
        validate_on_save = True


async def _insert(document):
    await document.insert()


async def _insert_many(document):
    await type(document).insert_many([document])


async def _save(document):
    await document.save()


async def _replace(document):
    await document.replace()


WRITES = [_insert, _insert_many, _save, _replace]


@pytest.mark.parametrize("write", WRITES)
async def test_a_field_missing_from_the_object_is_validated_as_missing(write):
    async with init(Required):
        document = Required.model_construct(a=1)

        with pytest.raises(ValidationError) as raised:
            await write(document)

        assert [(e["loc"], e["type"]) for e in raised.value.errors()] == [
            (("c",), "missing")
        ]


@pytest.mark.parametrize("write", WRITES)
async def test_a_field_missing_from_the_object_takes_its_default(write):
    async with init(Lacking):
        document = Lacking()
        if write is _replace:
            await document.insert()
        del document.__dict__["b"]

        await write(document)

        assert document.b == "dflt"
        assert (await Lacking.get(document.id)).b == "dflt"


class Vault(BaseModel):
    code: str = "v"
    secret: Carrier = Field(
        default_factory=lambda: Carrier(pins=frozenset({Pin()})),
        exclude=True,
    )


class Strongbox(Document):
    vault: Vault = Vault()

    class Settings:
        validate_on_save = True


async def test_a_nested_model_that_is_excluded_and_holds_a_set_is_kept():
    async with init(Strongbox):
        strongbox = Strongbox(
            vault=Vault(
                secret=Carrier(pins=frozenset({Pin(label="mine")}), n=7)
            )
        )

        await strongbox.insert()

        assert strongbox.vault.secret.n == 7
        assert [p.label for p in strongbox.vault.secret.pins] == ["mine"]
