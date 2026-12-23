"""
Helpers for GraphQL with Strawberry (`pip install 'beanie[graphql]'`).

Two things: the `ObjectId` scalar for the ids of documents, and
`by_id_loader(Model)`, a `DataLoader` that reads the documents of many ids in
one query. The types are the ones the user writes. See docs/graphql.md.
"""

from typing import Any

from beanie._odm import binding
from beanie._odm.fields import BeanieObjectId, PydanticObjectId
from beanie._odm.utils.id_type import id_from_text
from beanie._optional import missing

try:
    from strawberry.dataloader import DataLoader
    from strawberry.types.scalar import scalar
except ModuleNotFoundError as error:
    raise missing(error) from error

__all__ = ["OBJECT_ID", "by_id_loader"]

_OBJECT_ID_SCALAR = scalar(
    name="ObjectId",
    description="The id of a MongoDB document, as text of 24 hex digits.",
    serialize=str,
    parse_value=PydanticObjectId,
)

OBJECT_ID: dict[Any, Any] = {
    PydanticObjectId: _OBJECT_ID_SCALAR,
    BeanieObjectId: _OBJECT_ID_SCALAR,
}
"""
The `scalar_map` of a schema that has fields of the id types of Beanie:
`strawberry.Schema(query=Query, config=StrawberryConfig(scalar_map=OBJECT_ID))`.
"""


def by_id_loader(
    model: Any, *, with_deleted: bool = False
) -> "DataLoader[Any, Any]":
    """
    A `DataLoader` of the documents of `model` by id: the ids asked for in one
    moment are read in one query, the answer is in the order of the ids, and
    an id that is not there gives `None`. Make one for each request (put it
    in the context), because a loader keeps what it read.

    Like every read of the ODM, the loader does not return a soft deleted
    document: the answer for its id is `None`. Pass `with_deleted=True` to
    get it. The argument has no effect on a model without soft delete.

    ```python
    loader = by_id_loader(Author)
    author = await loader.load(book.author_id)
    ```
    """

    async def load(keys: list[Any]) -> list[Any]:
        ids = [id_from_text(model, key) for key in keys]
        query = {"_id": {"$in": ids}}
        if with_deleted and binding.has_soft_delete(model):
            found = await model.find(query, with_deleted=True).to_list()
        else:
            found = await model.find(query).to_list()
        by_id = {document.id: document for document in found}
        return [by_id.get(i) for i in ids]

    return DataLoader(load_fn=load)
