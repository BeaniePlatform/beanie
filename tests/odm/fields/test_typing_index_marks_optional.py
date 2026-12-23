import operator
from typing import Annotated, Optional, Union

import pytest
from pydantic import BaseModel, create_model

from beanie._odm.utils.typing import get_index_attributes
from beanie.fields import Indexed

pytestmark = pytest.mark.unit

_INDEXED_STR = Annotated[str, Indexed(unique=True)]
_OPTIONAL_TYPING_ANNOTATION = operator.getitem(Optional, _INDEXED_STR)
_EXPLICIT_UNION_ANNOTATION = operator.getitem(Union, (None, _INDEXED_STR))

OptionalTypingAccount = create_model(
    "OptionalTypingAccount",
    email=(_OPTIONAL_TYPING_ANNOTATION, None),
)


class PipeUnionAccount(BaseModel):
    email: Annotated[str, Indexed(unique=True)] | None = None


ExplicitUnionAccount = create_model(
    "ExplicitUnionAccount",
    email=(_EXPLICIT_UNION_ANNOTATION, None),
)


@pytest.mark.parametrize(
    "model_cls",
    [
        OptionalTypingAccount,
        PipeUnionAccount,
        ExplicitUnionAccount,
    ],
)
def test_get_index_attributes_reads_indexed_inside_optional_unions(
    model_cls: type[BaseModel],
) -> None:
    field_info = model_cls.model_fields["email"]
    result = get_index_attributes(field_info, f"{model_cls.__name__}.email")

    assert result == (1, {"unique": True})
