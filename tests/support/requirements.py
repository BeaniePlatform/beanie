"""What a test needs from its environment and does not find: the one place
that decides between a skip and a failure. A need that is not met skips the
test with a reason; when the CI variable of that need is set (the CI job
starts the thing) the same case fails instead, so a missing service never
hides as a skip."""

import os
from typing import NoReturn

import pytest


def unmet(variable: str, skip_reason: str, fail_reason: str) -> NoReturn:
    """Skip the test with `skip_reason`; with `variable` set in the
    environment fail it with `fail_reason` (the name of the variable is put
    in front)."""
    if os.environ.get(variable):
        pytest.fail(f"{variable} is set but {fail_reason}")
    pytest.skip(skip_reason)
