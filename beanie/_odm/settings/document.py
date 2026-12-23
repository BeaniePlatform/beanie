from pydantic import ConfigDict, Field

from beanie._odm.fields import IndexModelField
from beanie._odm.fields.search import SearchIndex
from beanie._odm.fields.vector import AutoEmbedIndex, VectorIndex
from beanie._odm.settings.base import ItemSettings, StoredKeyName
from beanie._odm.settings.timeseries import TimeSeriesConfig


class DocumentSettings(ItemSettings):
    """
    Settings of a Document: everything in `ItemSettings` plus state tracking,
    revisions, indexes, time series, search and write behavior.
    """

    # Change tracking in memory
    use_state_management: bool = False
    # A nested object that changed is stored as one whole value
    state_management_replace_objects: bool = False
    # Keep the snapshot from prior to the most recent save
    state_management_save_previous: bool = False

    # Validate the document again before every save
    validate_on_save: bool = False
    # Protect against lost updates with a revision id
    use_revision: bool = False
    # delete() marks a document (`_deleted_at`) instead of removing the row
    use_soft_delete: bool = False

    # The names of the keys Beanie stores next to the fields. None
    # until init_beanie resolves them: the key the class declares, else
    # the 2.x name when v2_compatibility is on, else the default.
    revision_key: StoredKeyName | None = None
    deleted_key: StoredKeyName | None = None
    # Filled in at init: the v2_compatibility flag of the init_beanie call
    v2_compatibility: bool = False

    # Indexes to create; merge_indexes combines the index lists of a base
    # class and its subclass
    indexes: list[IndexModelField] = Field(default_factory=list)
    merge_indexes: bool = False

    # Set when the class is stored in a time series collection
    timeseries: TimeSeriesConfig | None = None

    # Atlas Search and vector indexes
    search_indexes: list[SearchIndex | VectorIndex | AutoEmbedIndex] = Field(
        default_factory=list
    )
    # On write, fills the vector field from the text source named by the
    # vector index; it works only when the index has an embedding provider
    # attached
    auto_embed: bool = True

    # Write fields that are None; False leaves them out of the document
    keep_nulls: bool = True

    # Create and update the $jsonSchema validator of the collection at init.
    # None: the manage_schema argument of init_beanie decides.
    manage_schema: bool | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)
