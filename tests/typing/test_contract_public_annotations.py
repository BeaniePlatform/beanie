"""The exported names of a public package say they live in the package
(`__module__` is rewritten), so a tool that resolves a string annotation with
`typing.get_type_hints` looks in the namespace of the package, not in the
private file that holds the code. A known limit, pinned here so that a change
of it is seen: a class whose annotations name something that only the private
file imports does not resolve."""

import typing

import pytest

from beanie.notebook import NotebookSession

pytestmark = pytest.mark.contract


def test_the_hints_of_a_class_use_the_namespace_of_the_package() -> None:
    with pytest.raises(NameError, match="AsyncMongoClient"):
        typing.get_type_hints(NotebookSession)
