"""The errors of the area `fastapi`."""

from beanie.exceptions._core import UsageError


class FastAPISetupError(UsageError):
    """A wrong argument or setup of a FastAPI helper (a limit, a lifespan)."""

    beanie_code = "fast_api_setup"
