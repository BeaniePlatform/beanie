"""The errors of the area `migrations`."""

from beanie.exceptions._core import (
    MigrationDefinitionError,
    NotFoundError,
    UsageError,
)


class MigrationSettingsError(UsageError):
    """A setting of `beanie migrate` is missing or has a value that cannot
    be read. The message says which one and where to set it."""

    beanie_code = "migration_settings"


class MigrationAnnotationError(MigrationDefinitionError, TypeError):
    """A parameter of a migration function has no usable document class."""

    beanie_code = "migration_annotation"


class MigrationFolderNotFoundError(NotFoundError):
    """The folder with the migration files is not there."""

    beanie_code = "migration_folder_not_found"
