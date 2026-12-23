"""A declaration of `Link` or `BackLink` must name a document class: a class or
the name of one is accepted, nothing or a class that is not a document is
refused with a `ModelError` and a hint when the model is created."""

import pytest
from pydantic import BaseModel, TypeAdapter

from beanie import Document
from beanie.exceptions import ModelError
from beanie.fields import BackLink, Link

pytestmark = pytest.mark.contract


class Lock(Document):
    key: str = ""


def declare(annotation):
    return type(
        "Declared",
        (BaseModel,),
        {"__annotations__": {"item": annotation}, "__module__": __name__},
    )


WRAPS = [lambda t: t, lambda t: t | None, lambda t: list[t]]


@pytest.mark.parametrize("kind", [Link, BackLink])
@pytest.mark.parametrize("wrap", WRAPS)
def test_a_declaration_with_a_document_class_is_accepted(kind, wrap):
    declare(wrap(kind[Lock]))


@pytest.mark.parametrize("kind", [Link, BackLink])
@pytest.mark.parametrize("wrap", WRAPS)
def test_a_declaration_with_the_name_of_a_class_is_accepted(kind, wrap):
    declare(wrap(kind["NotYetDefinedAnywhere"]))


@pytest.mark.parametrize("kind", [Link, BackLink])
@pytest.mark.parametrize("wrap", WRAPS)
@pytest.mark.parametrize("argument", [int, str, Lock | int, Lock | None])
def test_a_declaration_with_a_wrong_argument_is_refused(kind, wrap, argument):
    with pytest.raises(ModelError) as caught:
        declare(wrap(kind[argument]))
    text = str(caught.value)
    assert "item" in text
    assert "document class" in text.lower()


@pytest.mark.parametrize("kind", [Link, BackLink])
@pytest.mark.parametrize("wrap", WRAPS)
def test_a_declaration_with_no_argument_is_refused(kind, wrap):
    with pytest.raises(ModelError) as caught:
        declare(wrap(kind))
    text = str(caught.value)
    assert "item" in text
    assert "document class" in text.lower()


def test_the_two_declaration_texts_differ():
    with pytest.raises(ModelError) as bare:
        declare(Link)
    with pytest.raises(ModelError) as wrong:
        declare(Link[int])
    assert str(bare.value) != str(wrong.value)
    assert "int" in str(wrong.value)


def test_a_back_link_without_an_argument_says_what_to_write():
    with pytest.raises(ModelError) as caught:
        declare(BackLink)
    assert str(caught.value) == (
        "field 'item': BackLink must name the document class it points to, "
        "as in BackLink[MyDocument]. It was used without one."
    )
    assert caught.value.beanie_hint == (
        "Write the class in brackets, for example BackLink[Author]."
    )


def test_a_back_link_to_a_class_that_is_not_a_document_says_what_to_write():
    with pytest.raises(ModelError) as caught:
        declare(BackLink[int])
    assert str(caught.value) == (
        "field 'item': BackLink must name a document class, but it was "
        "given <class 'int'>."
    )
    assert caught.value.beanie_hint == (
        "Put a document class in the brackets, for example BackLink[Author]."
    )


def test_a_link_without_an_argument_says_what_to_write():
    with pytest.raises(ModelError) as caught:
        declare(Link)
    assert str(caught.value) == (
        "field 'item': Link must name the document class it points to, "
        "as in Link[MyDocument]. It was used without one."
    )
    assert caught.value.beanie_hint == (
        "Write the class in brackets, for example Link[Author]."
    )


def test_a_link_to_a_class_that_is_not_a_document_says_what_to_write():
    with pytest.raises(ModelError) as caught:
        declare(Link[int])
    assert str(caught.value) == (
        "field 'item': Link must name a document class, but it was "
        "given <class 'int'>."
    )
    assert caught.value.beanie_hint == (
        "Put a document class in the brackets, for example Link[Author]."
    )


def test_the_declaration_is_checked_in_a_document_and_a_type_adapter():
    with pytest.raises(ModelError):
        type(
            "BadDocument",
            (Document,),
            {"__annotations__": {"item": Link[int]}, "__module__": __name__},
        )
    with pytest.raises(ModelError):
        TypeAdapter(Link[int])
    with pytest.raises(ModelError):
        TypeAdapter(BackLink)
    TypeAdapter(Link[Lock])


def test_a_back_link_without_a_type_argument_is_refused_in_a_document():
    with pytest.raises(ModelError):
        type(
            "BadBackLinkDocument",
            (Document,),
            {"__annotations__": {"item": BackLink}, "__module__": __name__},
        )


def test_a_back_link_to_a_class_that_is_not_a_document_names_the_field():
    with pytest.raises(ModelError) as raised:
        type(
            "WorseBackLinkDocument",
            (Document,),
            {
                "__annotations__": {"number": BackLink[int]},
                "__module__": __name__,
            },
        )
    assert "number" in str(raised.value)
