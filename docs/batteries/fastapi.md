# FastAPI

`beanie.fastapi` has four small helpers for the things every FastAPI app with Beanie writes by hand: `beanie_lifespan`, `by_id`, `pagination`, and `add_beanie_error_handlers`. Install with:

```shell
pip install "beanie[fastapi]"
```

```python
from typing import Annotated

from fastapi import Depends, FastAPI

from beanie import Document
from beanie.queries import Page
from beanie.fastapi import (
    Pagination,
    add_beanie_error_handlers,
    beanie_lifespan,
    by_id,
    pagination,
)


class Product(Document):
    name: str
    price: float


app = FastAPI(
    lifespan=beanie_lifespan(  # (1)!
        connection_string="mongodb://localhost:27017",
        database="shop",
        document_models=[Product],
    )
)
add_beanie_error_handlers(app)  # (2)!


@app.get("/products/{id}")
async def read(
    product: Annotated[Product, Depends(by_id(Product))],
) -> Product:  # (3)!
    return product


@app.get("/products", response_model=Page[Product])
async def listing(
    page: Annotated[Pagination, Depends(pagination(max_limit=100))],
):  # (4)!
    return await Product.find().sort("name").paginate(**page.model_dump())
```

1. Opens the client, runs `init_beanie()`, and closes the client on shutdown (see [Lifespan](#lifespan)).
2. Translates `BeanieError` subclasses into structured HTTP responses (see [Errors of Beanie as answers](#errors-of-beanie-as-answers)).
3. Validates the path parameter against `Product`'s `id` type and returns 404 when missing (see [`by_id`](#by_id-a-document-or-404)).
4. Parses `limit`, `skip`, `cursor`, and `after` query parameters for `paginate()` (see [`pagination`](#pagination-limit-skip-cursor-after)).

## Lifespan

`beanie_lifespan()` starts Beanie when the app starts. It has two forms.

**A connection string and a database name.** The lifespan makes the client, calls `init_beanie` and closes the client when the app stops.

```python
app = FastAPI(
    lifespan=beanie_lifespan(
        connection_string="mongodb://localhost:27017",
        database="shop",
        document_models=[Product],
    )
)
```

**A database you made.** The lifespan only calls `init_beanie`. The client is yours, and you close it.

```python
app = FastAPI(
    lifespan=beanie_lifespan(database=db, document_models=[Product])
)
```

Other keyword arguments go to `init_beanie`.

The arguments are checked when you call `beanie_lifespan`, not when the app starts: `document_models` must be a list (one text raises `FastAPISetupError`), and an option that `init_beanie` does not have (`skip_indexs=True`) raises `FastAPISetupError` with its name. Entering a lifespan that is already running raises `StateError`; after it ended you can enter it again.

The result is a `BeanieLifespan`. It is also a context manager, so you can put it inside your own lifespan:

```python
@asynccontextmanager
async def lifespan(app):
    async with beanie_lifespan(
        connection_string=URI, database="shop", document_models=[Product]
    ):
        await warm_up_caches()
        yield
```

## `by_id`: a document or 404

`by_id(Product)` is a dependency that takes the id from the path and gives you the document.

| Request | Answer |
|---|---|
| id of an existing document | the document |
| id that is not in the database | 404 `{"detail": "Product not found"}` |
| not an id at all (`/products/abc`) | 422, the usual FastAPI validation error |

The 422 comes from FastAPI: it checks the path by the type of the `id` of the model, so a model with an `int` id expects an integer. `init_beanie()` refuses `id: Any` (`ModelError`), so `by_id` always has a concrete path type. This keeps 404 for "there is no such document".

The default name of the path parameter is `id`. For another name use `by_id(Product, param="product_id")` with `/shelf/{product_id}`. The name must be a Python name (not `product-id`, not `class`) and the model a `Document` class: otherwise `by_id` raises `FastAPISetupError` with a hint when you write it, not at the first request.

## `pagination`: limit, skip, cursor, after

`pagination()` reads the paging parameters from the query string and gives you a `Pagination`. Pass it to `paginate()`, see [Pagination](../odm/pagination.md) for the three modes.

```
GET /products?limit=20&skip=40      numbered pages
GET /products?limit=20              the first page
GET /products?limit=20&cursor=...   the next page, the cursor is page["next"]
GET /products?limit=20&after=65f... after the document with this id
```

- `max_limit` (default 100): the largest `limit`. A larger one is a 422.
- `default_limit`: used when the request has no `limit`. Default 20, or `max_limit` if that is smaller.
- Using more than one of `skip`, `cursor` and `after` is a 422.

A bad or foreign cursor makes `paginate()` raise `CursorError`, and a missing `after` document raises `AnchorNotFoundError`. Both come from `BeanieError`. FastAPI does not turn them into answers by itself. Catch them where you call `paginate()`, or register one handler:

```python
from fastapi.responses import JSONResponse

from beanie.exceptions import AnchorNotFoundError, CursorError


@app.exception_handler(CursorError)
async def bad_cursor(request, error):
    return JSONResponse({"detail": str(error)}, status_code=422)


@app.exception_handler(AnchorNotFoundError)
async def no_anchor(request, error):
    return JSONResponse({"detail": str(error)}, status_code=404)
```

## Errors of Beanie as answers

`add_beanie_error_handlers(app)` registers one handler per error class (it lives in `beanie.auth.starlette`, so a Starlette app without FastAPI imports it from there; `beanie.fastapi` re-exports the same function), the way FastAPI and Starlette do it for any class (`app.add_exception_handler(ErrorClass, handler)`). The class that is the most exact wins, so you add your own for a class the usual way and Beanie does not stand in its way:

| Error | Status | Header |
|---|---|---|
| `RevisionConflictError` | 409 | |
| `DocumentNotFoundError` (and its subclasses) | 404 | |
| `AuthRefusedError` (every refusal of [Auth](auth.md), for example `TooManyAttemptsError`, `BadCredentialsError`, `NotAllowedError`) | the `status` of its class (429, 401, 403, ...) | `Retry-After` in seconds for `TooManyAttemptsError`, `WWW-Authenticate` for a login that is refused |
| `AuthServiceUnavailableError` | 503 | `Retry-After` in seconds when known |
| any other `BeanieError` | 500 | |

The body is the one of FastAPI, `{"detail": {"message": ..., "hint": ..., "code": ...}}`. The message of an `AuthRefusedError` or `AuthServiceUnavailableError` is the fixed `public_text` of its class, never the text of the error itself. On a `WebSocket` connection, `AuthRefusedError` and `AuthServiceUnavailableError` close the socket with code `1008` (Policy Violation) instead of sending an HTTP body. For a `BeanieError` that is not in the table the text is **not shown**: the answer has a fixed phrase and the `code`, and the full text goes to the log `beanie.web`. The answers of FastAPI itself (404 for an unknown path, 422 for a bad input) are not changed.

```python
from fastapi import FastAPI

from beanie.fastapi import add_beanie_error_handlers

app = FastAPI()
add_beanie_error_handlers(app)
```

The same function works on a Starlette app. Do not print `error.__cause__` into an answer: its text can hold a value from the database.

### The same body in another framework: `describe`

`beanie.web.describe(error)` builds the body of the table above for any framework. It has no dependency on FastAPI. It takes a `BeanieError` and returns a dictionary with three keys:

```python
from beanie.exceptions import RevisionConflictError
from beanie.web import describe

describe(
    RevisionConflictError("the document changed", hint="read it again")
)
# {"message": "the document changed", "hint": "read it again", "code": "revision_conflict"}
```

`message` is the text of the error, `hint` is its hint or `None`, and `code` is the stable name of the error class (for example `revision_conflict` or `document_not_found`), or `None` for a class that has none. The cause of the error is never in the dictionary. `describe` does not decide which errors may be shown: it always gives the full text, so call it only for the classes you are ready to show, as the table does, and send a fixed phrase for the others. Put the result in your framework's answer, for example as `{"detail": describe(error)}` in the handler of an error class of Litestar or Flask.

## The `id` in the answer

FastAPI serializes a document by alias, so the `id` of a `Page[Product]` item is named `_id` in the JSON. To get `id` instead, use `response_model_by_alias=False` on the route.

## Other frameworks

The pagination is part of the core, so it works the same way in [Starlette](starlette.md), [Litestar](litestar.md) and [Flask](flask.md): call `paginate()` with your own parameters. The lifespan and `by_id` are for FastAPI only.
