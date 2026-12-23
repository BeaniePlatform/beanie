"""The flags of one init call, in one frozen object."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InitOptions:
    """
    What `init_beanie` and `add_database` hand to the
    class initializers, instead of a row of keyword arguments repeated in every
    signature. The defaults are the defaults of `init_beanie`.
    """

    allow_index_dropping: bool = False
    skip_indexes: bool = False
    skip_search_indexes: bool = False
    fast_start: bool = False
    wait_for_search_indexes: bool = False
    search_index_poll_interval: float = 2.0
    search_index_timeout: float = 300.0
    strict_settings: bool = True
    v2_compatibility: bool = False
    ignore_hidden_marker: bool = False
    shared_collections: bool = False
    manage_schema: bool = False

    @property
    def no_indexes(self) -> bool:
        """No index work: asked for, or implied by `fast_start`."""
        return self.skip_indexes or self.fast_start

    @property
    def no_search_indexes(self) -> bool:
        """No search index work: asked for, or implied by `fast_start`."""
        return self.skip_search_indexes or self.fast_start
