"""FastAPI dependencies and a router for `beanie.auth`."""

from beanie._optional import missing

try:
    from beanie.auth.fastapi._adapter import FastAPIAuth
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-fastapi") from error

__all__ = ["FastAPIAuth"]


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
