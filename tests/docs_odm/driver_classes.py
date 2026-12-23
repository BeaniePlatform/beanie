"""The public error classes of the driver, found once for the tests of the
table of wrapped errors, of the docs page and of the wrappers."""

import inspect
from types import ModuleType

import bson.errors as bson_errors
import pymongo.errors as pymongo_errors


def public_classes(module: ModuleType) -> set[type[Exception]]:
    return {
        value
        for name, value in vars(module).items()
        if not name.startswith("_")
        and inspect.isclass(value)
        and issubclass(value, Exception)
        and value.__module__.split(".")[0] in ("pymongo", "bson")
    }


DRIVER_CLASSES: list[type[Exception]] = sorted(
    public_classes(pymongo_errors) | public_classes(bson_errors),
    key=lambda cls: cls.__name__,
)
