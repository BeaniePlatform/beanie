"""
The settings the MCP server and the Admin panel share, written once.

`Limits` is how much a person or an agent may ask for and write, `PolicySettings`
adds what is visible and the ceiling mode and makes the `Policy`, and
`JournalSettings` says whether and how long the changes are kept. `McpConfig`
and `AdminConfig` both take them as a base, so a setting has one name, one
check and one default in both; only a default that suits one door better (the
cap of one write: 100 for an agent, 1000 for a person at the panel) is said
again by that door, with the same type.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode, RunMode
from beanie._rights_patterns import NonEmptyStr, matchers_from
from beanie.exceptions import PolicySettingsError
from beanie.platform.access._accounts import (
    SERVICE_COLLECTION,
    ServiceCollectionName,
    service_deny_matchers,
)
from beanie.platform.access._collection_rules import CollectionRules
from beanie.platform.access._journal import (
    DEFAULT_TTL,
    HistoryTtl,
    Journal,
    JournalStore,
    MemoryJournal,
)
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import Effective

# a limit: a whole number of 1 or more
Count = Annotated[int, Field(ge=1)]
# a scan of this many documents is warned about before it is refused
SCAN_WARN_DOCS = 100_000


class Limits(BaseModel):
    """How much one request may read, how long it may run and how many
    documents one write may change."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    default_limit: Count = 20
    max_limit: Count = 200
    max_time_ms: Count = 10_000
    max_scan_docs: Count | None = None
    max_affected: Count = 100
    # a real delete of rows a soft delete only marks
    allow_hard_delete: bool = False


class PolicySettings(Limits):
    """The limits, the ceiling mode and the collections that may be seen;
    `to_policy` makes the `Policy` of one person."""

    mode: Mode = Mode.READ_ONLY
    select_names: tuple[NonEmptyStr, ...] = ()
    select_prefixes: tuple[NonEmptyStr, ...] = ()
    exclude_names: tuple[NonEmptyStr, ...] = ()
    exclude_prefixes: tuple[NonEmptyStr, ...] = ()
    service_collection: ServiceCollectionName = SERVICE_COLLECTION

    def to_policy(self, person: Effective | None = None) -> Policy:
        """The policy of these settings for `person` (None: no person, the
        mode counts for every collection). The service collection holds
        users and token hashes: nobody may ever see or change it."""
        selected = matchers_from(self.select_names, self.select_prefixes)
        excluded = matchers_from(self.exclude_names, self.exclude_prefixes)
        return Policy(
            mode=self.mode,
            person=person,
            collections_allow=selected or None,
            collections_deny=service_deny_matchers(
                self.service_collection, exclude=excluded
            ),
            default_limit=self.default_limit,
            max_limit=self.max_limit,
            max_time_ms=self.max_time_ms,
            max_scan_docs=self.max_scan_docs,
            scan_warn_docs=min(
                SCAN_WARN_DOCS, self.max_scan_docs or sys.maxsize
            ),
            max_affected=self.max_affected,
            allow_hard_delete=self.allow_hard_delete,
        )


class JournalSettings(BaseModel):
    """Whether the changes are kept (`history`: None takes the default of the
    run), for how long, and the rules of each collection (`collections`)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    history: bool | None = None
    history_ttl: HistoryTtl = DEFAULT_TTL
    # the most entries the journal of a local run keeps in memory
    history_memory_entries: Count = 10_000
    # rules by collection name from the tables [collections.NAME] or from code
    collections: Mapping[str, CollectionRules] = Field(default_factory=dict)


def _non_blank_host(value: str) -> str:
    if not value.strip():
        raise PolicySettingsError(
            "allowed_hosts entries must be a non-empty host name",
            hint="Pass a non-blank host name such as 'admin.example.com'.",
        )
    return value


AllowedHost = Annotated[NonEmptyStr, AfterValidator(_non_blank_host)]


class DoorSettings(PolicySettings, JournalSettings):
    """What the MCP server and the panel have in common: the policy, the
    journal, the run mode and the allowed Host names."""

    run: RunMode = RunMode.LOCAL
    allowed_hosts: tuple[AllowedHost, ...] | None = None

    def hosts(self) -> tuple[str, ...]:
        """The names this door answers to when the list is given; none means
        the default for the bind address (loopback-only on loopback)."""
        return self.allowed_hosts or ()


def build_journal(
    database: AsyncDatabase[Any],
    config: DoorSettings,
    rules: Mapping[str, CollectionRules],
) -> JournalStore | None:
    """
    The journal of a door (the same for the panel and the MCP server), or None
    when it keeps none.

    `history` in the settings decides when it is set. Otherwise every run
    journals. A server or an embedded run, which may write for many people,
    keeps it in the service collection of the database; the local run keeps it
    in memory and writes nothing to the database (it is lost at a restart).
    `rules` give the span of one collection where it has its own.
    """
    if config.history is False:
        return None

    def ttl_of(name: str) -> HistoryTtl | None:
        return rules[name].ttl() if name in rules else None

    if config.run is RunMode.LOCAL:
        return MemoryJournal(
            ttl=config.history_ttl,
            ttl_of=ttl_of,
            capacity=config.history_memory_entries,
        )
    return Journal(
        database,
        config.service_collection,
        ttl=config.history_ttl,
        ttl_of=ttl_of,
    )
