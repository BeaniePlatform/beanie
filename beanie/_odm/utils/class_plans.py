"""The one place that forgets what the package learned about a class:
the parse plan (with the raw decoder and the Decimal128 walk) and the plans
of the native encoder. A path that sets a class up, or puts its settings back,
calls `forget_class_plans(cls)`; nothing else calls the two forgetting
functions."""

from typing import Any

from beanie._odm.utils.encoder import forget_native_plans
from beanie._odm.utils.parsing import reset_parse_plan


def forget_class_plans(cls: Any) -> None:
    """Forget the plans kept for `cls`; they are worked out again from what
    the class is when it is next used."""
    reset_parse_plan(cls)
    forget_native_plans(cls)
