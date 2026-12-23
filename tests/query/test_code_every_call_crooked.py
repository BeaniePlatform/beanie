"""Code from a client is read before it runs, so a call with arguments of the
wrong kind or number is a `CodeError` (a Beanie error with a hint), never a
bare TypeError, ValueError, KeyError or AttributeError (docs/batteries/
admin-data.md "Code instead of a pipeline"). Every function the reader allows
is called with no argument and with each crooked value as the one argument,
as the second one and as a keyword."""

from typing import Any

import pytest

from beanie.exceptions import BeanieError
from beanie.platform.explore._code import read_code, vocabulary

pytestmark = pytest.mark.unit

CROOKED_VALUES = [
    "None",
    "'x'",
    "0",
    "-1",
    "1.5",
    str(2**70),
    "True",
    "[]",
    "[1]",
    "{}",
    "{'a': None}",
    "{'': 1}",
    "{'$x': 1}",
    "()",
    "col('a')",
]


def sources(name: str) -> list[str]:
    found = [f"{name}()"]
    for value in CROOKED_VALUES:
        found += [
            f"{name}({value})",
            f"{name}(col('a'), {value})",
            f"{name}({value}, {value})",
            f"{name}(x={value})",
        ]
    return found


def names() -> list[str]:
    vocab = vocabulary()
    return [*vocab.functions, *vocab.operators, "col"]


@pytest.mark.parametrize("name", names())
def test_a_crooked_call_is_a_code_error(name):
    escaped: list[str] = []
    for source in sources(name):
        try:
            read_code(f"frame('orders').filter({source})", collection="orders")
        except BeanieError:
            continue
        except Exception as error:
            escaped.append(f"{type(error).__name__}: {error} <- {source}")
    assert not escaped, f"{len(escaped)} escaped, first: {escaped[:3]}"


def test_the_steps_of_the_builder_are_called_with_crooked_values_too():
    escaped: list[str] = []
    steps: Any = vocabulary().steps
    for step in steps:
        for source in sources(f"frame('orders').{step}"):
            try:
                read_code(source, collection="orders")
            except BeanieError:
                continue
            except Exception as error:
                escaped.append(f"{type(error).__name__}: {error} <- {source}")
    assert not escaped, f"{len(escaped)} escaped, first: {escaped[:3]}"
