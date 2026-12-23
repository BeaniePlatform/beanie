"""What the code reader refuses, one case per refusal (docs/batteries/
admin-data.md "Code instead of a pipeline": what the reader refuses). Each
answer is a `CodeError` (a `QueryError`) that says what was wrong and never an
unhandled exception. The reader never runs the code: imports, attribute names
with an underscore, comprehensions, `*` and `**`, f-strings, `getattr` and
`raw_stage` are all refused with the place and what is allowed."""

import pytest

from beanie.exceptions import CodeError, QueryError
from beanie.platform.explore._code import read_code

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "source",
    [
        "__import__('os').system('ls')",
        "import os",
        "open('/etc/passwd')",
        "eval('1')",
        "exec('1')",
        "compile('1', 'file', 'eval')",
        "getattr(frame('orders'), 'stages')",
        "().__class__.__bases__",
        "frame('orders').__class__",
        "frame('orders').stages",
        "frame('orders')._pending_filters",
        "frame('orders').raw_stage({'$out': 'stolen'})",
        "frame('orders').get_aggregation_pipeline()",
        "[row for row in range(10)]",
        "(row for row in range(10))",
        "{row: 1 for row in range(3)}",
        "lambda: 1",
        "frame('orders').facet(total=lambda: 1)",
        "frame('orders').facet(total=lambda branch, other: branch)",
        "f'{1}'",
        "frame('orders').limit(1) if 1 else 2",
        "frame('orders')[0]",
        "frame('orders').limit(*[1])",
        "frame('orders').filter(**{'plan': 1})",
        "await frame('orders')",
        "total := 1",
        "frame('orders').limit(1); frame('archive')",
        "print(1)",
        "frame",
        "'orders' * 1000000000",
        "10 ** 10 ** 10",
        "[1] * 1000000000",
        "frame('orders').limit(1) is None",
        "1 in [1]",
        "not frame('orders')",
        "-'orders'",
        "-True",
        "-[1]",
        "~5",
    ],
)
def test_anything_outside_the_list_is_refused(source):
    with pytest.raises(QueryError):
        read_code(source)


@pytest.mark.parametrize(
    "source, words",
    [
        ("-" * 3900 + "1", "too large or too deep"),
        ('frame("orders")\x00', "cannot be read"),
        ('"text".upper()', "upper"),
        ("+5", "this operator"),
        ('frame("orders").filter(col("paid") & col("sent"))', "does not fit"),
        ('frame("orders").filter(col("paid") | 5)', "does not fit"),
        ('frame("orders").filter(~col("flag"))', "does not fit"),
        ("not 5", "this operator"),
        ("b'bytes'", "this kind of value"),
        ("1j", "this kind of value"),
        ("...", "this kind of value"),
        ('frame("orders").filter({1: 2})', "key that is not text"),
        ('frame("orders").filter({**{"plan": 1}})', "key that is not text"),
        ("frame(5)", "frame takes the name of a collection"),
        ('frame("")', "frame takes the name of a collection"),
        ("frame()", "frame takes the name of a collection"),
        ('frame("orders").filter(col(5) > 1)', "col takes a field path"),
        ('frame("orders").filter(col("$plan") > 1)', "col takes a field path"),
        ('frame("orders").filter(col("") > 1)', "col takes a field path"),
        ("Frame(5)", "Frame takes one of the given models"),
        ('"text"()', "a call of this value"),
        ("5()", "a call of this value"),
        ('frame("orders").nosuch("plan")', "nosuch"),
        ('frame("orders").limit(', "line 1"),
        ('frame("orders").limit(1, 2, 3, 4)', "does not fit"),
    ],
)
def test_a_refusal_says_what_was_wrong(source, words):
    with pytest.raises(CodeError, match=words):
        read_code(source)


@pytest.mark.parametrize("source", [None, "", "   "])
def test_the_code_must_be_text(source):
    with pytest.raises(QueryError):
        read_code(source)


def test_a_plain_value_is_not_a_query():
    with pytest.raises(CodeError, match="must make a query"):
        read_code('"just text"')


def test_a_refusal_says_where_and_what_is_allowed():
    with pytest.raises(QueryError) as caught:
        read_code("frame('orders').raw_stage({'$out': 'stolen'})")
    assert "raw_stage" in caught.value.message
    assert caught.value.beanie_hint
    assert "limit" in caught.value.beanie_hint


def test_names_that_are_not_on_the_list_are_refused_with_the_list():
    with pytest.raises(QueryError) as caught:
        read_code("os.system('ls')")
    assert "os" in caught.value.message
    assert "frame" in (caught.value.beanie_hint or "")


def test_javascript_in_a_filter_is_refused_by_the_reader_itself():
    # filter() refuses $where at the call, so the reader fails before the gate
    # of the data service is reached
    with pytest.raises(QueryError, match="JavaScript"):
        read_code('frame("orders").filter({"$where": "1"})')


def test_javascript_through_op_is_refused_by_op_itself():
    with pytest.raises(QueryError, match="JavaScript"):
        read_code(
            'frame("orders").with_columns(total=Op("$function", col("amount")))'
        )


@pytest.mark.parametrize(
    "source, value",
    [
        ('frame("orders").filter({"plan": frame("archive")})', "NamedBuilder"),
        ('frame("orders").filter({"plan": Sum("amount")})', "Sum"),
    ],
)
def test_a_value_that_a_pipeline_cannot_hold_is_refused_with_a_hint(
    source, value
):
    with pytest.raises(CodeError, match=value) as caught:
        read_code(source)
    assert "text, numbers, lists and objects" in caught.value.beanie_hint
