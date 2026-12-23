"""Dependencies: a document by id, and the paging parameters."""

import inspect
import keyword
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Generic, TypeVar

from fastapi import HTTPException, Query
from pydantic import BaseModel

from beanie import Document
from beanie._odm.utils.id_type import id_type_of
from beanie.exceptions import FastAPISetupError

DocT = TypeVar("DocT", bound=Document)

DEFAULT_LIMIT = 20


class _ById(Generic[DocT]):
    """The callable behind `by_id`. FastAPI reads its signature (through the
    public `inspect.signature`, which honors `__signature__`), so the path
    parameter gets its name and type from there. `tests/fastapi/test_signature_contract.py`
    checks on a real FastAPI that it still works."""

    def __init__(self, model: type[DocT], param: str) -> None:
        if not (isinstance(model, type) and issubclass(model, Document)):
            raise FastAPISetupError(
                f"by_id takes a Document class, not {model!r}",
                hint="Pass the class: by_id(Product).",
            )
        if (
            not isinstance(param, str)
            or not param.isidentifier()
            or keyword.iskeyword(param)
        ):
            raise FastAPISetupError(
                f"by_id(param={param!r}) is not a name a Python argument "
                "can have",
                hint='Use a plain name such as param="product_id" and the '
                "path /{product_id}.",
            )
        self._model = model
        self._param = param
        self.__signature__ = inspect.Signature(
            [
                inspect.Parameter(
                    param,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    annotation=id_type_of(model),
                )
            ]
        )

    async def __call__(self, **path: Any) -> DocT:
        document = await self._model.get(path[self._param])
        if document is None:
            raise HTTPException(404, f"{self._model.__name__} not found")
        return document


def by_id(
    model: type[DocT], *, param: str = "id"
) -> Callable[..., Awaitable[DocT]]:
    """
    A dependency that loads a document by the id in the path, and answers
    404 when there is none. A malformed id is a 422, FastAPI checks it by the
    id type of the model.

        @app.get("/products/{id}")
        async def read(product: Annotated[Product, Depends(by_id(Product))]):
            return product

    `param` is the name in the path: `by_id(Product, param="product_id")`
    for `/shelf/{product_id}`.
    """
    return _ById(model, param)


class Pagination(BaseModel):
    """The paging parameters of a request. `model_dump()` is what
    `query.paginate(**...)` takes."""

    limit: int
    skip: int | None = None
    cursor: str | None = None
    after: str | None = None


def pagination(
    *, max_limit: int = 100, default_limit: int | None = None
) -> Callable[..., Pagination]:
    """
    A dependency for `?limit=&skip=&cursor=&after=`. The limit is at most
    `max_limit` (422 above it), `default_limit` when the request has none
    (20, or `max_limit` when that is smaller). Using more than one of `skip`,
    `cursor` and `after` is a 422.

        @app.get("/products", response_model=Page[Product])
        async def listing(page: Annotated[Pagination, Depends(pagination())]):
            return await Product.find().sort("name").paginate(
                **page.model_dump()
            )
    """
    if isinstance(max_limit, bool) or not isinstance(max_limit, int):
        raise FastAPISetupError(
            f"max_limit must be an integer, not {max_limit!r}",
            hint="Pass max_limit=100 or any whole number from 1.",
        )
    if max_limit < 1:
        raise FastAPISetupError(
            "max_limit must be 1 or more",
            hint="Pass max_limit=100 or any whole number from 1.",
        )
    if default_limit is None:
        default_limit = min(DEFAULT_LIMIT, max_limit)
    elif isinstance(default_limit, bool) or not isinstance(default_limit, int):
        raise FastAPISetupError(
            f"default_limit must be an integer, not {default_limit!r}",
            hint="Example: default_limit=20 with max_limit=100.",
        )
    if not 1 <= default_limit <= max_limit:
        raise FastAPISetupError(
            "default_limit must be between 1 and max_limit",
            hint="Example: default_limit=20 with max_limit=100.",
        )

    def read(
        limit: Annotated[int, Query(ge=1, le=max_limit)] = default_limit,
        skip: Annotated[int | None, Query(ge=0)] = None,
        cursor: str | None = None,
        after: str | None = None,
    ) -> Pagination:
        chosen = [m for m in (skip, cursor, after) if m is not None]
        if len(chosen) > 1:
            raise HTTPException(
                422, "use one of skip, cursor and after, not several"
            )
        return Pagination(limit=limit, skip=skip, cursor=cursor, after=after)

    return read
