"""Reverse-engineer schemas from a live MongoDB database, and report on your
models (`sensitive_fields`)."""

from beanie.platform.introspection._sensitive_fields import (
    ReportFormat,
    SensitiveField,
    render_report,
    sensitive_fields,
)

__all__ = [
    "ReportFormat",
    "SensitiveField",
    "render_report",
    "sensitive_fields",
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
