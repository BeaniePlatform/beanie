# Quickstart

This page takes you from an empty project to a working program with a MongoDB collection. You need Python 3.11 or newer and a running MongoDB server (6.0 or newer), for example on `localhost:27017`.

## Install

=== "pip"

    ```shell
    pip install --pre "beanie>=3.0.0b1"
    ```

=== "uv"

    ```shell
    uv add --prerelease=allow "beanie>=3.0.0b1"
    ```

=== "poetry"

    ```shell
    poetry add --allow-prereleases "beanie>=3.0.0b1"
    ```

`beanie-core` is installed automatically with Beanie; see [Native core](native-core.md).

## Define a model

A model is a class that inherits from `Document`. Its fields are Pydantic fields, and the class maps to one collection. By default the collection name is the class name.

```python
from typing import Annotated
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Indexed


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    description: str | None = None
    price: Annotated[float, Indexed()]
    category: Category
```

- Normal Python types work as in Pydantic. Nested Pydantic models, like `Category`, are stored inside the document.
- `Annotated[float, Indexed()]` marks a field that gets a MongoDB index.
- Every document has an `id` field. MongoDB fills it when the document is first saved.

More about models is in [Defining documents](defining-a-document.md).

## Connect

`init_beanie()` connects Beanie to a database and prepares the models you list. Call it once, before any other Beanie call, from inside an async function.

```python
from pymongo import AsyncMongoClient

from beanie import init_beanie


async def connect():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(database=client.shop, document_models=[Product])
```

It creates the indexes you declared. You can also give it a connection string instead of a client, see [Initialization](init.md).

## Insert

```python
async def example():
    await connect()

    tonys = Product(
        name="Tony's",
        price=5.95,
        category=Category(name="Chocolate"),
    )
    await tonys.insert()
    print(tonys.id)
```

After `insert()` the document has its `id`.

## Find

```python
    # One document by criteria
    product = await Product.find_one(Product.name == "Tony's")

    # Many documents, as a list
    cheap = await Product.find(Product.price < 10).sort("price").to_list()
```

`find_one()` returns the document or `None`. `find()` builds a query, and `to_list()` runs it. The criteria are written with the model's own fields, so your editor can complete them and check them. See [Finding](find.md).

## Update

```python
    assert product is not None
    await product.set({Product.price: 6.5})
```

`set()` changes the field in the database and in the object. To change many documents with one query, call `update()` on a find query. See [Updating](update.md).

## Delete

```python
    await product.delete()
```

See [Deleting](delete.md).

## The whole program

```python title="quickstart.py" hl_lines="18 24 27 30 34"
from typing import Annotated
import asyncio

from pydantic import BaseModel
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.fields import Indexed


class Category(BaseModel):
    name: str


class Product(Document):
    name: str
    description: str | None = None
    price: Annotated[float, Indexed()]  # (1)!
    category: Category


async def main():
    client = AsyncMongoClient("mongodb://localhost:27017")
    await init_beanie(
        database=client.shop, document_models=[Product]
    )  # (2)!

    await Product(
        name="Tony's", price=5.95, category=Category(name="Chocolate")
    ).insert()

    product = await Product.find_one(Product.name == "Tony's")  # (3)!
    assert product is not None
    await product.set({Product.price: 6.5})  # (4)!

    cheap = await Product.find(Product.price < 10).sort("price").to_list()
    print([item.name for item in cheap])

    await product.delete()


asyncio.run(main())
```

1. `Annotated[float, Indexed()]` declares a single-field MongoDB index on `price` while keeping `float` as the field's static type.
2. `init_beanie()` binds `Product` to `client.shop`, validates model settings, and creates declared indexes.
3. `Product.name == "Tony's"` builds a typed filter expression checked against the model's fields.
4. `set()` updates the field atomically in MongoDB and reloads the in-memory document.

## Where to go next

- [Defining documents](defining-a-document.md): fields, settings, collection names.
- [Relations](relations.md): links between documents.
- [Migrations](migrations.md): changing the data when your models change.
