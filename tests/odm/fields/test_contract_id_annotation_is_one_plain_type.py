"""docs/odm/defining-a-document.md "The id field": the id is one plain type, for
example `id: PydanticObjectId`, with or without `None`. An id annotation that is
a list, a dict or a `type[...]` is refused when the models are set up, not at
the first insert."""

import pytest

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract


class ListId(Document):
    id: list[int]


class MappingId(Document):
    id: dict[str, int]


class ClassId(Document):
    id: type[int]


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="init_beanie accepts an id that is a list, a dict or a type[...] and the first insert fails in the driver; init must refuse it with a ModelError that names the class and the id",
)
@pytest.mark.parametrize(
    "model, annotation",
    [
        pytest.param(ListId, "list[int]", id="a-list"),
        pytest.param(MappingId, "dict[str, int]", id="a-dict"),
        pytest.param(ClassId, "type[int]", id="a-type"),
    ],
)
async def test_an_id_that_is_not_one_plain_type_is_refused_when_the_models_are_set_up(
    model: type[Document],
    annotation: str,
):
    with pytest.raises(ModelError) as caught:
        async with init(model):
            pass

    assert model.__name__ in str(caught.value)
    assert annotation in str(caught.value)
    assert caught.value.beanie_hint == (
        "Annotate id with one plain type, for example id: PydanticObjectId, "
        "with or without None."
    )
