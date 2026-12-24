"""
Beanie: an async ODM for MongoDB.

The root holds the base classes and the start. Everything else is imported
from the module of what it is:

    from beanie import Document, init_beanie
    from beanie.fields import Indexed, Link, PydanticObjectId
    from beanie.actions import before_event, Insert
    from beanie.exceptions import BeanieError

The names that used to live here still import, with a DeprecationWarning that
names the new import.
"""

from beanie._moved import old_names, publish
from beanie._odm.utils.init import InitResult, init_beanie
from beanie.database import Database
from beanie.documents import Document, DocumentConfig, View, ViewConfig

__version__ = "3.0.0b2"
__all__ = [
    "Database",
    "Document",
    "DocumentConfig",
    "InitResult",
    "View",
    "ViewConfig",
    "init_beanie",
]

publish(__name__, ["InitResult", "init_beanie"])
__getattr__ = old_names(__name__)
