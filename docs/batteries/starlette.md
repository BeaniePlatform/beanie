# Starlette

Beanie needs no adapter in Starlette. Start it in the lifespan: make the client and call `init_beanie` before the app serves requests, close the client when it stops.

```python
from contextlib import asynccontextmanager

from pymongo import AsyncMongoClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie import Document, init_beanie


class Product(Document):
    name: str
    price: float


@asynccontextmanager
async def lifespan(app):
    mongo = AsyncMongoClient("mongodb://localhost:27017")
    try:
        await init_beanie(database=mongo.shop, document_models=[Product])
        yield
    finally:
        await mongo.close()


async def create(request: Request) -> JSONResponse:
    product = await Product(**await request.json()).insert()
    return JSONResponse({"id": str(product.id)}, status_code=201)


async def read(request: Request) -> JSONResponse:
    product = await Product.get(request.path_params["id"])
    if product is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(product.model_dump(mode="json"))


app = Starlette(
    routes=[
        Route("/products", create, methods=["POST"]),
        Route("/products/{id}", read),
    ],
    lifespan=lifespan,
)
```

Run it with `uvicorn module:app`. Every worker process runs the lifespan once, so each has its own client, which is what you want.

Notes:

- Use `model_dump(mode="json")` to answer with a document. It turns `id` and dates into text.
- Do not make the client at import time. It belongs to the event loop that first uses it, and uvicorn makes that loop after your module is imported.
- Users and permissions: the [auth battery](auth.md) has a Starlette adapter (`beanie.auth.starlette`) with a backend for the standard `AuthenticationMiddleware`, `requires()`, CSRF checks, and `add_beanie_error_handlers(app)` (see [Errors of Beanie as answers](fastapi.md#errors-of-beanie-as-answers)).
- A FastAPI app is the same thing with `FastAPI(lifespan=lifespan)`.
