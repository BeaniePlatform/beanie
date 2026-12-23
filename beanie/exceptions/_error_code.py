"""The code of an error that must have one. Internal: not a public name, the
readers inside Beanie (the panel, the web layers) use it."""

from beanie.exceptions._core import BeanieError


class MissingErrorCodeError(BeanieError):
    """An error of Beanie has no `beanie_code`: a defect of Beanie, never of
    the person who got it (every error of Beanie has one)."""

    beanie_code = "missing_error_code"


def code_of(error: BeanieError) -> str:
    """The `beanie_code` of an error that must have one (a notebook error, a
    container error, an OAuth error). An error without one is a defect that
    is said, not hidden behind a made up string."""
    code = error.beanie_code
    if code is None:
        name = type(error).__name__
        raise MissingErrorCodeError(
            f"the error {name} has no beanie_code",
            hint=f"Every error of Beanie has a beanie_code: give {name} a "
            "code (the argument code of its constructor, or a class value).",
            code="error_without_code",
        )
    return code
