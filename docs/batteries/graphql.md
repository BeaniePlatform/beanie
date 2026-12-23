# GraphQL

Beanie does not make a GraphQL schema for you. It gives two small helpers for [Strawberry](https://strawberry.rocks/): a scalar for the id of a document, and a loader that reads many documents by id in one query. The types are yours.

```shell
pip install "beanie[graphql]"
```

Without the extra, `import beanie.graphql` raises `MissingDependencyError` that names it. The examples use the new `strawberry.pydantic` module of Strawberry, which needs Pydantic 2.11 or newer. The helpers themselves do not.

## A document as a type

A subclass of the document, decorated with `strawberry.pydantic.type`, is a GraphQL type. The `id` of a document is a `PydanticObjectId` (or `BeanieObjectId`), which GraphQL does not know. `OBJECT_ID` is the `scalar_map` that names both as the scalar `ObjectId`, a text of 24 hex digits:

```python
import strawberry
from strawberry.schema.config import StrawberryConfig

from beanie import Document
from beanie.graphql import OBJECT_ID


class Author(Document):
    name: str


@strawberry.pydantic.type
class AuthorType(Author):
    pass


@strawberry.type
class Query:
    @strawberry.field
    async def authors(self) -> list[AuthorType]:
        return [
            AuthorType(**a.model_dump())
            for a in await Author.find().to_list()
        ]


schema = strawberry.Schema(
    query=Query, config=StrawberryConfig(scalar_map=OBJECT_ID)
)
result = await schema.execute("{ authors { id name } }")
# {"authors": [{"id": "6b03...", "name": "ann"}]}
```

`ObjectId` is also the type of an argument: `author(id: ObjectId!)`.

## A link is an id and a loader

Strawberry cannot read a `Link[Author]` field. The class fails when it is made, with `ValueError: Not supported beanie.fields.Link[...]`. Keep the id in the type and read the document in a field. A field that reads the database for every row asks one question per row; a `DataLoader` collects the ids of one request and asks once:

```python
from pydantic import BaseModel

from beanie import Document
from beanie.fields import PydanticObjectId
from beanie.graphql import by_id_loader


class Book(Document):
    title: str
    author_id: PydanticObjectId | None = None


class AuthorRow(BaseModel):
    id: str
    name: str


@strawberry.pydantic.type
class AuthorOut(AuthorRow):
    pass


@strawberry.type
class BookType:
    title: str
    author_id: strawberry.Private[PydanticObjectId | None]

    @strawberry.field
    async def author(self, info: strawberry.Info) -> AuthorOut | None:
        if self.author_id is None:
            return None
        doc = await info.context["authors"].load(self.author_id)
        return (
            None
            if doc is None
            else AuthorOut(id=str(doc.id), name=doc.name)
        )


@strawberry.type
class BookQuery:
    @strawberry.field
    async def books(self) -> list[BookType]:
        return [
            BookType(title=b.title, author_id=b.author_id)
            for b in await Book.find().sort("title").to_list()
        ]


schema = strawberry.Schema(query=BookQuery)
result = await schema.execute(
    "{ books { title author { name } } }",
    context_value={"authors": by_id_loader(Author)},
)
# {"books": [{"title": "b1", "author": {"name": "ann"}}, ...]}
```

Four books, three of them with an author (two different authors), cost one query for the authors, not three. In a web app make the loader for each request and put it in the context, because a loader keeps what it read.

## by_id_loader

`by_id_loader(Model)` returns a Strawberry `DataLoader`.

- The ids asked for in one moment are one query (`{"_id": {"$in": [...]}}`).
- The answer is in the order of the ids you asked for, the same id twice gives the same document twice, and an id that is not there gives `None`.
- The type of the id comes from the model. For a model whose id is an ObjectId, the key may be an `ObjectId`, a `PydanticObjectId` or a text of 24 hex digits (it is turned into an ObjectId). For a model with `id: str` or `id: int` the key is used as it is: a text of 24 hex digits stays text and finds the row whose id is that text.
- Like every read of the ODM, and like a link ([Soft delete](../odm/soft-delete.md)), the loader does not return a soft deleted document: the answer for its id is `None`. `by_id_loader(Model, with_deleted=True)` returns it. The argument has no effect on a model without soft delete.

## Limits

- Strawberry's Pydantic module ignores Pydantic aliases in the schema and does not accept `Link` and `BackLink` fields. Write the types that GraphQL shows by hand, as above.
- Only the helpers above are in `beanie.graphql`. There is no type generator, and no other GraphQL library is covered.
