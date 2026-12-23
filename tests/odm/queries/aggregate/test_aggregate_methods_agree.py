"""BEANI-1753: `sum`, `avg`, `min` and `max` exist on the model class and on
the query. The class methods only call `find_all().<name>()`, so the body is
written once; the signatures and the texts are written twice, because the
public signatures and docstrings are visible code (no generated methods). This
test keeps the two copies the same: the class method has the parameters of the
query method as the keys of one typed list (`ScopedAggregateOptions`, BEANI-2071)
plus `with_children` and `with_deleted`, with the same annotations, the same
return type, and a docstring that names the same parameters (the settings of
the query method stand in `options`).

Mutation: add a parameter to one copy, or rename one in a docstring, and the
test turns red."""

import inspect
import re
import typing

import pytest

from beanie import Document
from beanie.queries import (
    FindMany,
    ScopedAggregateOptions,
    ScopedDistinctOptions,
    ScopeOptions,
)

pytestmark = pytest.mark.unit

NAMES = ("sum", "avg", "min", "max")
CLASS_ONLY = {"cls", "with_children", "with_deleted"}


def _parameters(function):
    return {
        name: (parameter.annotation, parameter.default, parameter.kind)
        for name, parameter in inspect.signature(function).parameters.items()
        if name not in {"self", "cls"}
    }


def _documented(function) -> set[str]:
    return set(re.findall(r":param (\w+):", inspect.getdoc(function) or ""))


@pytest.mark.parametrize("name", NAMES)
def test_the_class_method_has_the_parameters_of_the_query_method(name):
    # the class method takes the settings of the query method as the keys of
    # one typed list, `ScopedAggregateOptions` (BEANI-2071), and adds the scope
    on_class = _parameters(getattr(Document, name))
    on_query = _parameters(getattr(FindMany, name))
    assert set(on_class) == {"field", "options"}
    assert on_class["field"] == on_query["field"]
    hints = typing.get_type_hints(ScopedAggregateOptions)
    named = {
        k: v
        for k, v in on_query.items()
        if k not in {"field", "pymongo_kwargs"}
    }
    # the same keys, with the annotation of the query method, plus the scope
    # and the driver names; and no option that has no sense for a sum.
    # On the query method `ignore_cache` defaults to None (inherit from the
    # source query, BEANI-2198), so its annotation is `bool | None`, while
    # `ScopedAggregateOptions` (total=False) omits the key when unset (`bool`).
    expected_annotations = {
        k: (hints[k] | None if k == "ignore_cache" else hints[k])
        for k in named
    }
    assert expected_annotations == {k: v[0] for k, v in named.items()}
    assert CLASS_ONLY - {"cls"} <= set(hints)
    for refused in (
        "fetch_links",
        "nesting_depth",
        "nesting_depths_per_field",
    ):
        assert refused not in hints
    # the driver names are the keys of the list that the scope does not own
    driver_names = set(typing.get_type_hints(ScopedDistinctOptions)) - set(
        typing.get_type_hints(ScopeOptions)
    )
    assert set(hints) - set(named) - CLASS_ONLY <= driver_names


@pytest.mark.parametrize("name", NAMES)
def test_the_return_types_are_the_same(name):
    assert (
        inspect.signature(getattr(Document, name)).return_annotation
        == inspect.signature(getattr(FindMany, name)).return_annotation
    )


@pytest.mark.parametrize("name", NAMES)
def test_the_docstrings_name_the_same_parameters(name):
    on_class = _documented(getattr(Document, name)) - CLASS_ONLY
    on_query = _documented(getattr(FindMany, name))
    # the settings of the query method are the keys of `options`
    assert on_class - {"options"} == on_query - {
        "session",
        "ignore_cache",
        "pymongo_kwargs",
    }
    assert on_query  # the text names the parameters at all


def test_the_distinct_list_has_no_ignore_cache_and_no_link_option():
    hints = typing.get_type_hints(ScopedDistinctOptions)
    for refused in (
        "ignore_cache",
        "fetch_links",
        "nesting_depth",
        "nesting_depths_per_field",
    ):
        assert refused not in hints
