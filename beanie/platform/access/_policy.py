from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from beanie._modes import Mode
from beanie._rights import WRITE_RIGHTS, Right, without_blind_writes
from beanie._rights_patterns import Matcher, Prefix, matches_any
from beanie.exceptions import PolicyError, PolicySettingsError
from beanie.platform.access._role import BLIND_WRITE_HINT, Effective


def _right_names(rights: Iterable[Right]) -> list[str]:
    """The labels of the rights, as a person reads them in a role or a token
    (View, Query, Change, ...)."""
    return sorted(r.label for r in rights)


@dataclass(frozen=True, slots=True)
class Policy:
    """
    What a session may do, and how much it may ask for.

    Defaults are the safe ones: read-only, system collections denied, small
    results, short time limits, no unbounded writes. Nothing here can grant
    more than the mode allows.
    """

    mode: Mode = Mode.READ_ONLY
    collections_allow: tuple[Matcher, ...] | None = None
    collections_deny: tuple[Matcher, ...] = (Prefix("system."),)
    per_collection_mode: tuple[tuple[Matcher, Mode], ...] = ()
    # What the person holds, from their roles and their token: the one merge
    # (`effective()`). It only narrows what the mode above allows. None: no
    # person, the mode counts for every collection.
    person: Effective | None = None

    default_limit: int = 20
    max_limit: int = 200
    max_skip: int = 10_000
    max_time_ms: int = 10_000
    max_response_bytes: int = 256_000
    max_string_len: int = 2_000
    max_pipeline_stages: int = 25
    max_filter_depth: int = 16
    max_affected: int = 100
    allow_unbounded_write: bool = False
    allow_regex: bool = True
    # a real delete of rows a soft delete only marks (hard=True) is off
    # until the server is told it may be done
    allow_hard_delete: bool = False
    scan_warn_docs: int = 100_000
    max_scan_docs: int | None = None

    def __post_init__(self) -> None:
        for matcher, mode in self.per_collection_mode:
            if not mode.rights <= self.mode.rights:
                raise PolicySettingsError(
                    f"the mode for {matcher!r} ({mode.value}) is above the "
                    f"policy mode ({self.mode.value}); a per-collection mode "
                    "may only lower the abilities",
                    hint="Lower the mode of the pattern, or raise the policy mode.",
                )
        for name in (
            "default_limit",
            "max_limit",
            "max_time_ms",
            "max_pipeline_stages",
            "max_filter_depth",
            "max_affected",
            "scan_warn_docs",
            "max_response_bytes",
            "max_string_len",
        ):
            if getattr(self, name) < 1:
                raise PolicySettingsError(
                    f"{name} must be at least 1",
                    hint="Give a whole number of 1 or more.",
                )
        if self.max_skip < 0:
            raise PolicySettingsError(
                "max_skip must be 0 or more",
                hint="Give a whole number of 0 or more.",
            )
        if (
            self.max_scan_docs is not None
            and self.max_scan_docs < self.scan_warn_docs
        ):
            raise PolicySettingsError(
                "max_scan_docs cannot be below scan_warn_docs",
                hint="Raise max_scan_docs or lower scan_warn_docs.",
            )
        if self.default_limit > self.max_limit:
            raise PolicySettingsError(
                "default_limit cannot exceed max_limit",
                hint="Lower default_limit or raise max_limit.",
            )

    def _mode_rights(self, collection: str) -> frozenset[Right]:
        """The data rights allowed by the policy mode and per-collection mode."""
        rights = self.mode.rights
        for matcher, mode in self.per_collection_mode:
            if matcher.matches(collection):
                rights = rights & mode.rights
        return rights

    def collection_allowed(self, name: str) -> bool:
        """Deny matchers win over allow matchers; a collection the person
        holds no data right on is not available at all."""
        if matches_any(self.collections_deny, name):
            return False
        if self.collections_allow is not None and not matches_any(
            self.collections_allow, name
        ):
            return False
        if self.person is None:
            return True
        if not self.person.sees(name):
            return False
        return any(
            self.person.holds(right, name) for right in self._mode_rights(name)
        )

    def rights_of(
        self,
        collection: str,
        granted: Mapping[str, frozenset[Right]] | None = None,
    ) -> frozenset[Right]:
        """
        The data rights this policy gives for a collection: a write right
        only together with View.

        The mode, the person (their roles and their token), the
        per-collection override and the privileges the database user really
        has (`granted`, keyed by collection with `*` as a fallback) are
        intersected, so each can only remove rights.
        """
        return without_blind_writes(self._held_on(collection, granted))

    def _held_on(
        self,
        collection: str,
        granted: Mapping[str, frozenset[Right]] | None,
    ) -> frozenset[Right]:
        if not self.collection_allowed(collection):
            return frozenset()
        rights = self._mode_rights(collection)
        if self.person is not None:
            rights = frozenset(
                r for r in rights if self.person.holds(r, collection)
            )
        if granted is not None:
            allowed = granted.get(collection, granted.get("*"))
            rights = rights & allowed if allowed is not None else frozenset()
        return rights

    def rights_anywhere(self) -> frozenset[Right]:
        """The data rights this policy gives on at least one collection: the
        mode, narrowed by what the person (their roles and their token)
        holds somewhere. What a tool list may offer."""
        rights = self.mode.rights
        if self.person is None:
            return rights
        held = self.person.rights_somewhere()
        return without_blind_writes(r for r in rights if r in held)

    def require(
        self,
        collection: str,
        right: Right,
        granted: Mapping[str, frozenset[Right]] | None = None,
    ) -> None:
        if not self.collection_allowed(collection):
            raise PolicyError(
                f"the collection '{collection}' is not available under "
                "this policy",
                hint="List the collections to see which ones can be used.",
            )
        allowed = self.rights_of(collection, granted)
        if right in allowed:
            return
        if right in WRITE_RIGHTS and right in self._held_on(
            collection, granted
        ):
            raise PolicyError(
                f"{right.label} needs {Right.READ.label} on '{collection}', "
                f"which you do not hold",
                hint=BLIND_WRITE_HINT,
            )
        have = ", ".join(_right_names(allowed)) or "nothing"
        raise PolicyError(
            f"{right.label} is not among the rights you "
            f"hold on '{collection}'",
            hint=f"Your rights here: {have}. Ask for the missing right.",
        )

    def clamp_limit(self, limit: int | None) -> tuple[int, str | None]:
        """A usable limit, and a note when the request had to be reduced."""
        if limit is None:
            return self.default_limit, None
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise PolicyError(
                f"limit must be a whole number, got {limit!r}",
                hint=f"Ask for 1 to {self.max_limit} documents.",
            )
        if limit < 1:
            raise PolicyError(
                f"limit must be at least 1, got {limit}",
                hint=f"Ask for 1 to {self.max_limit} documents.",
            )
        if limit > self.max_limit:
            return (
                self.max_limit,
                f"limit {limit} was reduced to the maximum of "
                f"{self.max_limit}",
            )
        return limit, None


def missing_tool_error(right: Right) -> PolicyError:
    """Refusal when a person does not hold a tool-level right."""
    return PolicyError(
        f"{right.label} is not among the rights you hold",
        hint="Ask for the missing right.",
    )
