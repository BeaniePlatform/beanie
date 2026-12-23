"""More attacks on the code reader, by kind (docs/batteries/admin-data.md
"Code instead of a pipeline"): formatting of text, attributes by name and
dunder paths, generators and comprehensions, big values and big numbers, other
code. Each must end as a `CodeError` (never another exception, never a hang)
and must not allocate much memory."""

import time
import tracemalloc

import pytest

from beanie import Document
from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: float = 0


MODELS = {"Product": Product}
LIMIT_BYTES = 8_000_000
LIMIT_SECONDS = 3.0


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def short(source):
    """A short test id (a very long one breaks the environment on Windows)."""
    return source[:40].replace(chr(10), " ")


def refused(source):
    """Read the code, expect a CodeError; return (peak bytes, seconds)."""
    tracemalloc.start()
    started = time.monotonic()
    try:
        with pytest.raises(CodeError):
            read_code(source, models=MODELS)
        return tracemalloc.get_traced_memory()[1], time.monotonic() - started
    finally:
        tracemalloc.stop()


FORMATTING = [
    "frame('a').limit(len(f'{1:>2000000000}'))",
    "frame('a').filter({'a': f'{1:>2000000000}'})",
    "frame('a').filter({'a': '%2000000000d' % 1})",
    "frame('a').filter({'a': '%*d' % (2000000000, 1)})",
    "frame('a').filter({'a': '{0:>2000000000}'.format(1)})",
    "frame('a').filter({'a': '{0.__class__}'.format(1)})",
    "frame('a').filter({'a': f'{Product.__dict__}'})",
    "frame('a').filter({'a': f'{Product.name!r}'})",
    "frame('a').filter({'a': b'x' % ()})",
    "frame('a').filter({'a': 'x'.format()})",
    "frame('a').filter({'a': str.format('x')})",
]

ATTRIBUTES = [
    "getattr(Product, '__dict__')",
    "getattr(Product, 'name')",
    "getattr(frame('a'), 'limit')(1)",
    "frame('a').__class__",
    "frame('a').limit.__self__",
    "frame('a').limit.__globals__",
    "frame('a').limit.__func__.__globals__",
    "Product.__init__.__globals__",
    "Product.__class__.__mro__",
    "Product.__subclasses__()",
    "Product.name.__class__",
    "Product.name.__dict__",
    "().__class__.__bases__[0].__subclasses__()",
    "''.__class__.__mro__",
    "vars(Product)",
    "dir(Product)",
    "type(Product)",
    "setattr(Product, 'x', 1)",
    "delattr(Product, 'x')",
    "frame('a')._pipeline",
    "frame('a')._source",
]

GENERATORS = [
    "list(x for x in range(10**9))",
    "sum(x for x in range(10**9))",
    "[x for x in range(10**9)]",
    "{x: x for x in range(10**9)}",
    "{x for x in range(10**9)}",
    "frame('a').limit(next(x for x in [1]))",
    "frame('a').limit([x for x in [1]][0])",
    "(yield 1)",
    "(lambda: (yield))()",
    "[(yield) for _ in [1]]",
    "frame('a').limit((x := 5))",
    "iter(lambda: 1, 0)",
    "list(iter(int, 1))",
    "range(10**12)",
    "list(range(10**12))",
    "sorted(range(10**12))",
    "max(range(10**12))",
    "tuple(map(int, range(10**12)))",
    "await frame('a')",
    "async for x in y: pass",
]

BIG_VALUES = [
    "frame('a').filter({'a': 'x' * 10**9})",
    "frame('a').filter({'a': 'x' * 10**6})",
    "frame('a').filter({'a': [0] * 10**8})",
    "frame('a').filter({'a': 2 ** 2 ** 2 ** 2 ** 2})",
    "frame('a').filter({'a': 9 ** 9 ** 9})",
    "frame('a').filter({'a': 10 ** 10 ** 6})",
    "frame('a').filter({'a': 1 << 10**9})",
    "frame('a').filter({'a': 1 << 100000000000})",
    "frame('a').filter({'a': 10**5000 // 3})",
    "frame('a').filter({'a': 1 / 0})",
    "frame('a').filter({'a': 1 % 0})",
    "frame('a').filter({'a': 1 // 0})",
    "frame('a').filter({'a': 'x' + 'y' * 10**9})",
    "frame('a').filter({'a': -(10 ** 100000)})",
    "frame('a').filter({'a': 1e999 ** 2})",
    "frame('a').filter({'a': " + "1" * 5000 + "})",
    "frame('a').filter({'a': " + "'x'" + " + 'x'" * 4000 + "})",
    "frame('a').filter({'a': " + repr("x" * 20000) + "})",
    "frame('a').filter({'a': b'" + "x" * 20000 + "'})",
    "frame('a').filter(" + "{'a': 1, " * 800 + "}" * 800 + ")",
    "frame('a').filter({"
    + ", ".join(f"'k{i}': {i}" for i in range(5000))
    + "})",
    "frame('a').limit(1,)" + "," * 100000,
]

SYNTAX = [
    "",
    "   ",
    "\x00",
    "frame('a')\x00.limit(1)",
    "frame('a').limit(1); import os",
    "import os",
    "__import__('os')",
    "exec('1')",
    "eval('1')",
    "compile('1', 'x', 'eval')",
    "open('x')",
    "print(1)",
    "breakpoint()",
    "input()",
    "globals()",
    "locals()",
    "frame('a').limit(1) if 1 else 2",
    "del x",
    "x = 1",
    "class A: pass",
    "def f(): pass",
    "with x: pass",
    "while True: pass",
    "for x in y: pass",
    "lambda: 1",
    "*a",
    "frame('a').limit(*[1])",
    "frame('a').limit(**{'n': 1})",
    "frame(*['a'])",
    "﻿frame('a')",
    "frame('a')  # " + "x" * 100000,
    "frame('\x00')",
    "f'{' + 'x' * 10",
    "frame('a').limit(1)\n" * 5000,
]


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", FORMATTING, ids=short)
def test_formatting_of_text_is_refused(source):
    peak, seconds = refused(source)
    assert peak < LIMIT_BYTES
    assert seconds < LIMIT_SECONDS


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", ATTRIBUTES, ids=short)
def test_attributes_by_name_and_dunder_paths_are_refused(source):
    peak, seconds = refused(source)
    assert peak < LIMIT_BYTES
    assert seconds < LIMIT_SECONDS


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", GENERATORS, ids=short)
def test_generators_and_comprehensions_are_refused(source):
    peak, seconds = refused(source)
    assert peak < LIMIT_BYTES
    assert seconds < LIMIT_SECONDS


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", BIG_VALUES, ids=short)
def test_big_values_are_refused(source):
    peak, seconds = refused(source)
    assert peak < LIMIT_BYTES
    assert seconds < LIMIT_SECONDS


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", SYNTAX, ids=short)
def test_other_code_is_refused(source):
    peak, seconds = refused(source)
    assert peak < LIMIT_BYTES
    assert seconds < LIMIT_SECONDS


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "source",
    [
        "Product.find(Product.no_such_field == 1).frame()",
        "Product.no_such_thing",
        "Product.find().no_such_method()",
    ],
)
def test_an_unknown_name_on_a_model_is_a_code_error(source):
    refused(source)
