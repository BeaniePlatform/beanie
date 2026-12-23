"""Typing check for `ref()`: the helper types a class-side field as a
`FieldRef` of its type in both checkers, with no plugin. Run by `pyright` and
`mypy`; nothing executes."""

from typing import assert_type

from beanie import Document
from beanie.fields import FieldRef, ref


class Article(Document):
    title: str


def check_ref_types_a_field() -> None:
    assert_type(ref(Article.title), FieldRef[str])
    # the result is a reference: it compares and sorts as one
    _equal = ref(Article.title) == "a"
    _greater = ref(Article.title) > "a"
