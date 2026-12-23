"""
The notebook of Beanie, in the admin panel and outside it.

`setup()` gives a cell its client, database, chart and models in one call: in
the panel it returns what the process of the notebook made, outside it reads
the address of the database from the environment.
"""

from beanie.notebook._limits import NotebookLimits
from beanie.notebook._session import NotebookSession, setup

__all__ = ["NotebookLimits", "NotebookSession", "setup"]


# The names of this package are defined in its private submodules (the files
# stay small); they count as public by the package path, so `__module__` is
# set to the package, as in Pydantic. A test checks that each of these names
# is defined in a file of this package.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace[name]
        if getattr(value, "__module__", "").startswith(__name__ + "._"):
            value.__module__ = __name__


_publish()
del _publish
