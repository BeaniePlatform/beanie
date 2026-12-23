"""MRO checks for `Document` and `View` interface mixins.

Because `beanie._odm.interfaces` mixins declare `@abstractmethod` markers
without `ABCMeta`, base-class ordering alone determines whether a concrete
mixin wins over an abstract stub. These tests ensure no abstract stub wins
MRO resolution on `Document` or `View`.
"""

import pytest

from beanie import Document, View
from beanie._odm.enums import ModelType

pytestmark = pytest.mark.unit


def _abstract_method_names(cls: type) -> set[str]:
    """Every method name declared `@abstractmethod` directly on any base in
    `cls.__mro__`."""
    names: set[str] = set()
    for base in cls.__mro__:
        for name, member in vars(base).items():
            if getattr(member, "__isabstractmethod__", False):
                names.add(name)
    return names


def _assert_no_abstract_stub_wins(cls: type) -> None:
    for name in sorted(_abstract_method_names(cls)):
        resolved = getattr(cls, name, None)
        assert resolved is not None, (
            f"{cls.__name__}.{name} has no resolved attribute, "
            "despite being declared abstract in its MRO"
        )
        is_still_abstract = getattr(resolved, "__isabstractmethod__", False)
        assert not is_still_abstract, (
            f"{cls.__name__}.{name} resolves to an abstract stub, not a "
            f"real implementation; check base-class order in {cls.__name__}"
        )


def test_document_never_resolves_an_abstract_stub():
    _assert_no_abstract_stub_wins(Document)


def test_view_never_resolves_an_abstract_stub():
    _assert_no_abstract_stub_wins(View)


def test_document_get_model_type_is_the_real_implementation():
    assert Document.beanie_model.model_type is ModelType.Document
    assert not getattr(Document.get_model_type, "__isabstractmethod__", False)


def test_document_find_one_is_the_real_implementation():
    assert Document.find_one is not None
    assert not getattr(Document.find_one, "__isabstractmethod__", False)
