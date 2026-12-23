# Litestar

Beanie needs no adapter in Litestar. Start it in a lifespan context manager: make the client and call `init_beanie` before the app serves requests, close the client when it stops.

```python
from contextlib import asynccontextmanager

from litestar import Litestar, get, post
from litestar.exceptions import NotFoundException
from litestar.params import FromPath, JSONBody
from pydantic import BaseModel
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float


class NewProduct(BaseModel):
    name: str
    price: float


@asynccontextmanager
async def beanie_lifespan(app):
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    try:
        await init_beanie(database=mongo.shop, document_models=[Product])
        yield
    finally:
        await mongo.close()


@post("/products")
async def create(data: JSONBody[NewProduct]) -> dict:
    product = await Product(**data.model_dump()).insert()
    return {"id": str(product.id)}


@get("/products/{product_id:str}")
async def read(product_id: FromPath[str]) -> dict:
    product = await Product.get(product_id)
    if product is None:
        raise NotFoundException()
    return product.model_dump(mode="json")


app = Litestar([create, read], lifespan=[beanie_lifespan])
```

Run it with `litestar run` or `uvicorn module:app`.

Notes:

- `lifespan=` takes a list of context managers. `on_startup` and `on_shutdown` also work, but then you keep the client in a global to close it. The context manager keeps it in one place.
- Use a Pydantic model for the request body (`NewProduct`) and give the response as a dict from `model_dump(mode="json")`. It turns `id` and dates into text.
- The `JSONBody` and `FromPath` markers are how recent Litestar versions (2.25 and newer) want body and path parameters declared. Older versions accept plain `data: NewProduct` and `product_id: str`.
- Do not make the client at import time. It belongs to the event loop that first uses it.
- To turn `BeanieError` exceptions into structured JSON error bodies in a Litestar exception handler, use `beanie.web.describe(error)` (see [The same body in another framework: `describe`](fastapi.md#the-same-body-in-another-framework-describe)).
