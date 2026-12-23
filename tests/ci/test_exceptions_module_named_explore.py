"""BEANI-1888 (decision 78 A point 2): the private error module of the explore
package is named like the area, `beanie.exceptions._explore`, not `_query`."""

import importlib

import pytest

import beanie.exceptions as exceptions


def test_the_error_module_is_named_like_the_area() -> None:
    module = importlib.import_module("beanie.exceptions._explore")
    assert module.CodeError is exceptions.CodeError
    assert module.MalformedQueryError is exceptions.MalformedQueryError
    assert module.RecipeError is exceptions.RecipeError
    assert (
        module.QueryStoreUnavailableError
        is exceptions.QueryStoreUnavailableError
    )


def test_the_old_module_name_is_gone() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("beanie.exceptions._query")
