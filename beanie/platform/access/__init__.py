"""
Rights in front of the database.

    from beanie.platform.access import AccessRole, Collections, Effective, Principal

The public core is small: `AccessRole`
(a role with its collections), `Collections`, `Mode`, `RunMode` and `Right`
(the ceiling, run modes and the data rights), `Effective` (what a person
holds, the one evaluator), `Principal` (who is asking), `Name` and `Prefix`
(the two matchers of collection names), `holds` (does it hold a right on a
collection), `describe_error` (the words of an error that are safe to show,
with its hint). Its errors, `AccessError`, `PolicyError` and
`ExpectedCountError`, live in `beanie.exceptions`. The service, the policy,
the data gateway and the helpers are internal and may change without a word.
"""

from beanie import _moved
from beanie._modes import Keep, Mode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access._audited import describe_error
from beanie.platform.access._principal import Principal, holds
from beanie.platform.access._role import AccessRole, Collections, Effective

__all__ = [
    "AccessRole",
    "Collections",
    "Effective",
    "Keep",
    "Mode",
    "Name",
    "Prefix",
    "Principal",
    "Right",
    "RunMode",
    "describe_error",
    "holds",
]

_moved.publish(__name__, __all__)
for _neutral in (Keep, Mode, Name, Prefix, Right, RunMode):
    _neutral.__module__ = __name__
