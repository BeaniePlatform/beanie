"""
The names of the environment variables that Beanie reads. A program that
starts Beanie (a service file, a container, a deploy script) sets them, so the
value of a member is a promise and the name of a member is internal. The
registry is in `tests/ci/wire_surface.json`.
"""

from enum import StrEnum

from beanie._wire import wire


@wire("env", literals=True)
class EnvName(StrEnum):
    # the connection string of a command (the first is the common one)
    URI = "BEANIE_URI"
    CONNECTION_URI = "BEANIE_CONNECTION_URI"
    CONNECTION_STRING = "BEANIE_CONNECTION_STRING"
    MONGODB_DSN = "BEANIE_MONGODB_DSN"
    MONGODB_URI = "BEANIE_MONGODB_URI"
    # the database name of a command
    DB = "BEANIE_DB"
    DB_NAME = "BEANIE_DB_NAME"
    DATABASE_NAME = "BEANIE_DATABASE_NAME"
    # the configuration file, the panel secret, and encryption root keys
    CONFIG = "BEANIE_CONFIG"
    SECRET = "BEANIE_SECRET"
    KEYS = "BEANIE_KEYS"
    # the notebook container and its panel
    NOTEBOOK_URI = "BEANIE_NOTEBOOK_URI"
    NOTEBOOK_MODELS = "BEANIE_NOTEBOOK_MODELS"
    NOTEBOOK_DSN = "BEANIE_NOTEBOOK_DSN"
    NOTEBOOK_DATABASE = "BEANIE_NOTEBOOK_DATABASE"
    NOTEBOOK_RUNNER_TOKEN = "BEANIE_NOTEBOOK_RUNNER_TOKEN"
    NOTEBOOK_GATEWAY_TOKEN = "BEANIE_NOTEBOOK_GATEWAY_TOKEN"
    CHECK_NONCE = "BEANIE_CHECK_NONCE"


# every variable that can hold the connection string, and the database name,
# in the order they are read: one list for every command
URI_ENV_NAMES = (
    EnvName.URI,
    EnvName.CONNECTION_URI,
    EnvName.CONNECTION_STRING,
    EnvName.MONGODB_DSN,
    EnvName.MONGODB_URI,
)
DB_ENV_NAMES = (EnvName.DB, EnvName.DB_NAME, EnvName.DATABASE_NAME)
