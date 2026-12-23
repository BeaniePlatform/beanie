"""Single source of truth for Admin session timeout defaults."""

from __future__ import annotations

from datetime import timedelta

DEFAULT_IDLE = timedelta(minutes=30)
DEFAULT_ABSOLUTE = timedelta(hours=10)
