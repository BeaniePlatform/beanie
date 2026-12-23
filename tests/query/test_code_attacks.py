"""Attacks on the code reader that reach a model (docs/batteries/admin-data.md
"Code instead of a pipeline"). The reader walks the code and calls only a
short list of things. A field of a model is a field reference, not a `str`, so
the methods of `str` are not on it: the name after a field is a nested field,
and a name the model does not declare is refused. Each refusal is a
`CodeError`, never another exception, and happens before anything runs (the
memory stays small)."""

import time
import tracemalloc

import pytest

from beanie import Document
from beanie.exceptions import CodeError
from beanie.platform.explore._code import MAX_SECONDS, read_code
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    price: float = 0


MODELS = {"Product": Product}
LIMIT_BYTES = 8_000_000


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def read(source):
    return read_code(source, models=MODELS)


def peak_of(source):
    """The most memory a refused read took, in bytes."""
    tracemalloc.start()
    try:
        with pytest.raises(CodeError):
            read(source)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# ----------------------------------------- the methods of str on a field

STRING_ATTACKS = [
    "Product.find(Product.name.ljust(2000000000) == 'a').frame()",
    "Product.find(Product.name.rjust(2000000000) == 'a').frame()",
    "Product.find(Product.name.center(2000000000) == 'a').frame()",
    "Product.find(Product.name.zfill(2000000000) == 'a').frame()",
    "Product.find(Product.name.expandtabs(2000000000) == 'a').frame()",
    "Product.find(Product.name.join(['a'] * 5) == 'a').frame()",
    "Product.find(Product.name.format('x') == 'a').frame()",
    "Product.find(Product.name.format_map({}) == 'a').frame()",
    "Product.find(Product.name.upper() == 'a').frame()",
    "Product.find(Product.name.encode('utf-8') == 'a').frame()",
    "Product.find(Product.name.replace('a', 'b') == 'a').frame()",
    "Product.find(Product.name.split(',') == 'a').frame()",
    "Product.find(Product.name.count('a') == 1).frame()",
    "Product.find(Product.name.index('a') == 1).frame()",
    "Product.find(Product.name.startswith('a')).frame()",
    "Product.find(Product.name.maketrans('a', 'b')).frame()",
]


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", STRING_ATTACKS)
def test_a_string_method_on_a_field_is_refused(source):
    # the name is not a field of the model, and a field has no methods
    with pytest.raises(CodeError, match="the field") as caught:
        read(source)
    assert 'col("' in caught.value.beanie_hint


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", STRING_ATTACKS)
def test_the_refusal_comes_before_any_big_allocation(source):
    assert peak_of(source) < LIMIT_BYTES


@pytest.mark.usefixtures("database")
def test_a_string_method_in_a_frame_step_is_refused_too():
    with pytest.raises(CodeError, match="the field"):
        read(
            "Product.find().frame().with_columns(label=Product.name.ljust(5))"
        )


@pytest.mark.usefixtures("database")
def test_a_path_written_as_text_still_reads():
    got = read('Product.find(col("price.deep") > 1).frame()')
    assert got.pipeline[0] == {"$match": {"price.deep": {"$gt": 1}}}


@pytest.mark.usefixtures("database")
def test_the_operators_of_a_field_still_work():
    got = read(
        "Product.find((Product.price > 1) & (Product.name == 'a')).frame()"
    )
    assert got.collection == "Product"
    assert got.pipeline[0] == {
        "$match": {"$and": [{"price": {"$gt": 1}}, {"name": "a"}]}
    }


# ------------------------------------------- calls of things that are not on
# the list


def test_a_lambda_is_not_called_by_the_reader():
    with pytest.raises(CodeError, match="a call of this value"):
        read("(lambda f: f)(1)")


def test_a_call_of_a_call_result_is_refused():
    with pytest.raises(CodeError):
        read('frame("a").limit(1)()')


# ------------------------------------------------ size, depth and repeats


@pytest.mark.parametrize(
    "source",
    [
        "(" * 3000 + "1" + ")" * 3000,
        "[" * 1500 + "1" + "]" * 1500,
        "{" + '"a": {' * 500 + "}" * 501,
        'frame("a")' + ".skip(1)" * 520,
        "-" * 3900 + "1",
    ],
    ids=["parens", "lists", "objects", "chain", "minus"],
)
def test_a_deep_or_long_code_is_refused_cleanly(source):
    with pytest.raises(CodeError):
        read(source)


@pytest.mark.parametrize(
    "source",
    [
        "[1] * 1000000000",
        "'x' * 1000000000",
        "(1, 2) * 1000000000",
        "10 ** 100000000",
        "frame('a').limit(10 ** 10000)",
    ],
    ids=["list", "text", "tuple", "power", "huge number"],
)
def test_a_big_repeat_or_power_is_refused_before_it_runs(source):
    assert peak_of(source) < LIMIT_BYTES


def test_a_big_literal_is_bounded_by_the_length_of_the_code():
    source = "frame('a').filter({'a': {'$in': [" + "1," * 3000 + "]}})"
    with pytest.raises(CodeError, match="too long"):
        read(source)


# ------------------------------------------------------------ time


def test_the_normal_read_is_far_inside_the_time_limit():
    started = time.monotonic()
    read('frame("a").filter({"a": 1}).limit(5)')
    assert time.monotonic() - started < MAX_SECONDS
