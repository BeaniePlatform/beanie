"""The suggested options of a client for Queryable Encryption."""

from pymongo.encryption_options import AutoEncryptionOpts

from beanie._encryption._driver import VAULT, local_key
from beanie._odm.fields.encrypted import Keys
from beanie.exceptions import UsageError


def client_encryption_options(
    keys: Keys, database_name: str
) -> AutoEncryptionOpts:
    """The suggested `auto_encryption_opts` of the client of a model with a
    `MongoQueryable` field, for a user with no special needs:

        client = AsyncMongoClient(
            url,
            auto_encryption_opts=client_encryption_options(keys, "shop"),
        )

    It holds what `init_beanie` needs to see in the client: the local key
    that Beanie derives from `keys`, the key vault `<database_name>.__keyVault`
    and `bypass_query_analysis=True`. A user with other needs (TLS, a login, a
    pool, an own KMS) builds the options as they like: only these three
    things must stay as they are here.

    :param keys: the `Keys(root=...)` given to `init_beanie`
    :param database_name: the database of the models
    :raises UsageError: `keys` is not a `Keys`, or the name is empty
    """
    if not isinstance(keys, Keys):
        raise UsageError(
            f"keys must be Keys(root=...), got {type(keys).__name__}",
            hint="Pass the same Keys(root=secret_bytes) as to init_beanie.",
        )
    if not isinstance(database_name, str) or not database_name:
        raise UsageError(
            "the database name must be a text that is not empty",
            hint='Write client_encryption_options(keys, "shop").',
        )
    return AutoEncryptionOpts(
        {"local": {"key": local_key(keys)}},
        f"{database_name}.{VAULT}",
        bypass_query_analysis=True,
    )
