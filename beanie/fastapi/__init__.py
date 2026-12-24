"""
Four small helpers for FastAPI apps: the lifespan that starts Beanie, a
dependency that loads a document by id (404 when it is missing), a dependency
for the paging parameters, and error handlers (`add_beanie_error_handlers`)
for Beanie errors. Install with `pip install "beanie[fastapi]"`.
"""

from beanie._optional import missing

try:
    from beanie.fastapi._depends import Pagination, by_id, pagination
    from beanie.fastapi._lifespan import BeanieLifespan, beanie_lifespan
except ModuleNotFoundError as error:
    raise missing(error, extra="fastapi") from error

from beanie.auth.starlette import add_beanie_error_handlers

__all__ = [
    "BeanieLifespan",
    "Pagination",
    "add_beanie_error_handlers",
    "beanie_lifespan",
    "by_id",
    "pagination",
]


# The names of this package are defined in its private submodules (the files
# stay small); they count as public by the package path, so `__module__` is
# the package, as in Pydantic. A test checks that each of these names is
# defined in a file of this package.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace[name]
        if getattr(value, "__module__", "").startswith(__name__ + "._"):
            value.__module__ = __name__


_publish()
del _publish
