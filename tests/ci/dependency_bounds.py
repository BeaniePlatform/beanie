"""The one reading of a lower bound, shared by the tests of the floors."""

from packaging.requirements import Requirement
from packaging.version import Version


def lowest(requirement: Requirement) -> Version | None:
    """The lowest version a requirement allows, or None without a bound."""
    bounds = [
        Version(s.version)
        for s in requirement.specifier
        if s.operator in (">=", "==", "~=")
    ]
    return min(bounds) if bounds else None
