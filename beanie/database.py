"""
Choosing and preparing the database.

    from beanie.database import Database, add_database
"""

from beanie._moved import publish
from beanie._odm.database_context import (
    Database,
    DatabaseRef,
)
from beanie._odm.privileges import Privileges
from beanie._odm.utils.init.prepare import (
    add_database,
)
from beanie._odm.utils.init.server_info import ServerInfo

__all__ = [
    "Database",
    "DatabaseRef",
    "Privileges",
    "ServerInfo",
    "add_database",
]

publish(__name__, __all__)
