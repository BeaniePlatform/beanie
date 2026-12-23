"""The part of Beanie that turns errors into answers of a web application.
`describe(error)` depends on no web framework: it builds the body that an
adapter of a framework sends (`beanie.auth.starlette.add_beanie_error_handlers`
is the one for Starlette and FastAPI)."""

from beanie.web._describe import describe

__all__ = ["describe"]

# `describe` is defined in a private file; it counts as public by the package
# path, so `__module__` is the package, as in `beanie.fastapi`.
describe.__module__ = __name__
