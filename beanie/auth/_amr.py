"""
What `amr` (Authentication Methods References, RFC 8176) says about how a
person was proved: how many kinds of proof it shows. Used by the check of the
provider's claims and by the gate of the second factor.

Internal and temporary.
"""

from __future__ import annotations

from typing import Any, Final

# RFC 8176 section 2: what each method proves. Two methods of one kind are one
# factor (a password and a PIN are both something the person knows).
KNOWLEDGE: Final = frozenset({"pwd", "pin", "kba"})
POSSESSION: Final = frozenset({"otp", "sms", "tel", "hwk", "swk", "sc"})
INHERENCE: Final = frozenset({"fpt", "face", "iris", "retina", "vbm"})


def factors(amr: Any) -> int:
    """
    How many kinds of proof `amr` shows: 0, 1 or 2 (two or more count 2).
    `mfa` means the provider itself counted more than one factor. A claim that
    is not a list, and values that are not the lower case words of RFC 8176,
    prove nothing.
    """
    if not isinstance(amr, list | tuple):
        return 0
    words = {value for value in amr if isinstance(value, str)}
    kinds = sum(
        1 for group in (KNOWLEDGE, POSSESSION, INHERENCE) if words & group
    )
    if "mfa" in words:
        return max(kinds, 2)
    return kinds
