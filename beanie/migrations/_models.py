from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from beanie._time import utcnow
from beanie.documents import Document


class MigrationLog(Document):
    ts: datetime = Field(default_factory=utcnow)
    name: str
    is_current: bool
    applied: list[str] | None = None

    class Settings:
        name = "migrations_log"


class RunningDirections(StrEnum):
    FORWARD = "FORWARD"
    BACKWARD = "BACKWARD"


class RunningMode(BaseModel):
    direction: RunningDirections
    distance: int = 0
