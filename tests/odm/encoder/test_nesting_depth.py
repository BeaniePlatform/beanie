"""A value nested deeper than the walk allows, or one that contains itself,
raises NestingTooDeepError (a ModelError and a RecursionError) in every walk
and never crashes the process, also on a thread with a small stack and a
Python callback on every level. The limit is an implementation constant of the
native module: the tests take 850 levels (works) and 950 (refused)."""

import dataclasses
import threading
from collections.abc import Callable
from typing import Any

import beanie_core
import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import BeanieError, ModelError, NestingTooDeepError
from tests.support.database import init

pytestmark = pytest.mark.contract

Snapshot = beanie_core.Snapshot

WORKS = 850
FAILS = 950


def deep_dict(levels: int) -> dict[str, Any]:
    root: dict[str, Any] = {}
    cursor = root
    for _ in range(levels):
        cursor["x"] = {}
        cursor = cursor["x"]
    return root


def deep_list(levels: int) -> list[Any]:
    root: list[Any] = []
    cursor = root
    for _ in range(levels):
        inner: list[Any] = []
        cursor.append(inner)
        cursor = inner
    return root


def cycle_list() -> list[Any]:
    cycle: list[Any] = []
    cycle.append(cycle)
    return cycle


def cycle_dict() -> dict[str, Any]:
    loop: dict[str, Any] = {}
    loop["me"] = loop
    return loop


@dataclasses.dataclass
class Mark:
    position: int


class Chain(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    mark: Any = None
    child: "Chain | None" = None


def deep_chain(levels: int) -> Chain:
    node = Chain.model_construct(mark=Mark(0), child=None)
    for position in range(levels):
        node = Chain.model_construct(mark=Mark(position), child=node)
    return node


MARK_ENCODERS = {Mark: lambda mark: mark.position}


class Payload(Document):
    data: Any = None

    model_config = {"arbitrary_types_allowed": True}


@pytest.fixture
async def database():
    async with init(Payload) as database:
        yield database


@pytest.mark.parametrize("make", [deep_dict, deep_list])
def test_the_encoder_takes_850_levels_and_refuses_950(make):
    assert Encoder().encode(make(WORKS)) == make(WORKS)
    with pytest.raises(NestingTooDeepError) as caught:
        Encoder().encode(make(FAILS))
    assert isinstance(caught.value, BeanieError)
    assert isinstance(caught.value, RecursionError)


def test_a_chain_of_models_is_counted_like_containers():
    result = Encoder(custom_encoders=MARK_ENCODERS).encode(deep_chain(WORKS))
    levels = 0
    while result["child"] is not None:
        result = result["child"]
        levels += 1
    assert levels == WORKS
    with pytest.raises(NestingTooDeepError):
        Encoder(custom_encoders=MARK_ENCODERS).encode(deep_chain(FAILS))


@pytest.mark.parametrize("cycle", [cycle_list, cycle_dict])
def test_a_value_that_contains_itself_is_an_error_in_encode(cycle):
    with pytest.raises(NestingTooDeepError):
        Encoder().encode(cycle())
    with pytest.raises(NestingTooDeepError):
        Encoder().encode({"a": [cycle()]})


def test_the_nesting_error_is_a_model_error_and_a_recursion_error():
    with pytest.raises(NestingTooDeepError) as raised:
        Encoder().encode(cycle_list())

    assert isinstance(raised.value, ModelError)
    assert isinstance(raised.value, BeanieError)
    assert isinstance(raised.value, RecursionError)


@pytest.mark.parametrize("cycle", [cycle_list, cycle_dict])
def test_a_cycle_is_an_error_in_dump_and_in_the_snapshot(database, cycle):
    document = Payload(data=cycle())
    with pytest.raises(NestingTooDeepError) as dumped:
        Encoder.dump(document)
    with pytest.raises(NestingTooDeepError) as tree:
        encode_tree(document, True)
    assert isinstance(dumped.value, BeanieError)
    assert isinstance(tree.value, RecursionError)


@pytest.mark.parametrize("cycle", [cycle_list, cycle_dict])
@pytest.mark.parametrize(
    "walk",
    [
        lambda value: Snapshot.from_dict({"c": value}),
        lambda value: Snapshot.from_dict({}).equals(
            Snapshot.from_dict({"c": value})
        ),
        lambda value: Snapshot.from_dict({}).differing(
            Snapshot.from_dict({"c": value}), ["c"]
        ),
        lambda value: Snapshot.from_dict({}).changes(
            Snapshot.from_dict({"c": value})
        ),
    ],
    ids=["from_dict", "equals", "differing", "changes"],
)
def test_a_cycle_given_to_a_snapshot_walk_is_an_error(cycle, walk):
    with pytest.raises(NestingTooDeepError) as caught:
        walk(cycle())
    assert isinstance(caught.value, BeanieError)
    assert isinstance(caught.value, RecursionError)


def test_the_same_deep_value_is_fine_in_every_walk_of_a_snapshot():
    first = Snapshot.from_dict({"c": deep_dict(WORKS)})
    second = Snapshot.from_dict({"c": deep_dict(WORKS)})
    assert first.equals(second)
    assert first.changes(second) == {}
    assert first.differing(second, ["c.x.x"]) == []
    assert first.to_dict() == {"c": deep_dict(WORKS)}
    other = Snapshot.from_dict({"c": {"x": 1}})
    assert first.changes(other) == {"c.x": 1}
    assert first.changes(other, report=True) == {"c.x": 1}


def run_on_small_stack(function: Callable[[], Any]) -> Any:
    """Run `function` on a thread with a 256 KB stack, the smallest default of
    a supported platform."""
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = function()
        except BaseException as error:
            outcome["error"] = error

    old = threading.stack_size(256 * 1024)
    try:
        thread = threading.Thread(target=target)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(old)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def test_the_encoder_holds_on_a_small_stack_with_a_callback_on_every_level():
    chain = deep_chain(WORKS)
    too_deep = deep_chain(FAILS)

    def work() -> Any:
        encoded = Encoder(custom_encoders=MARK_ENCODERS).encode(chain)
        try:
            Encoder(custom_encoders=MARK_ENCODERS).encode(too_deep)
        except NestingTooDeepError as error:
            return encoded, error
        raise AssertionError("no error")

    encoded, error = run_on_small_stack(work)
    assert encoded["mark"] == WORKS - 1
    assert isinstance(error, RecursionError)


def test_every_walk_holds_on_a_small_stack():
    data = deep_dict(WORKS)
    too_deep = deep_dict(FAILS)
    lists = deep_list(WORKS)

    def work() -> Any:
        encoded = Encoder().encode(data)
        first = Snapshot.from_dict({"c": encoded})
        second = Snapshot.from_dict({"c": data})
        assert first.equals(second)
        assert first.changes(second) == {}
        assert first.changes(Snapshot.from_dict({"c": 1})) == {"c": 1}
        assert first.differing(second, ["c.x"]) == []
        back = first.to_dict()
        encoded_lists = Encoder().encode(lists)
        for walk in (
            lambda: Encoder().encode(too_deep),
            lambda: Snapshot.from_dict({"c": too_deep}),
        ):
            try:
                walk()
            except NestingTooDeepError:
                continue
            raise AssertionError("no error")
        return back, encoded_lists

    back, encoded_lists = run_on_small_stack(work)
    assert back == {"c": data}
    assert encoded_lists == lists


def test_a_deep_document_field_holds_in_dump_and_snapshot_on_a_small_stack(
    database,
):
    document = Payload(data=deep_dict(WORKS))
    too_deep = Payload(data=deep_dict(FAILS))

    def work() -> Any:
        dumped = Encoder.dump(document)
        tree = encode_tree(document, True)
        back = tree.to_dict()
        for walk in (
            lambda: Encoder.dump(too_deep),
            lambda: encode_tree(too_deep, True),
        ):
            try:
                walk()
            except NestingTooDeepError:
                continue
            raise AssertionError("no error")
        return dumped, back

    dumped, back = run_on_small_stack(work)
    assert back["data"] == dumped["data"]
