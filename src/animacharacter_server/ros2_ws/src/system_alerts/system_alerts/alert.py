from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import json
import math
from typing import TypeAlias


JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list['JsonValue'] | dict[str, 'JsonValue']
JsonDict: TypeAlias = dict[str, JsonValue]


class Level(IntEnum):
    """Severity levels for system alerts."""

    INFO = 0
    WARN = 1
    ERR = 2
    FATAL = 3


class AlertAction(IntEnum):
    """Actions requested over the ROS 2 alert topic."""

    RAISE = 1
    UPDATE = 2
    CLEAR = 3


class Event(IntEnum):
    """Events delivered to AlertListener callbacks."""

    RAISE = 1
    UPDATE = 2
    CLEAR = 3
    EXPIRED = 4


@dataclass(frozen=True, slots=True)
class Alert:
    """
    Immutable description of one system alert.

    ``id`` identifies the alert across publishers and listeners. ``ttl`` is
    measured in seconds; ``-1`` means it never expires and ``0`` means it is
    delivered once and expires immediately. ``meta`` is a normal Python
    dictionary whose values use JSON-compatible types.
    """

    id: str  # noqa: A003
    level: Level | int = Level.INFO
    ttl: float = -1.0
    msg: str = ''
    meta: JsonDict = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validate and normalize user supplied alert fields."""
        if not isinstance(self.id, str) or not self.id:
            raise ValueError('Alert id must be a non-empty string')
        if not isinstance(self.level, (Level, int)):
            raise TypeError('Alert level must be a Level')
        try:
            level = Level(self.level)
        except ValueError as exc:
            raise ValueError('Alert level must be INFO, WARN, ERR, or FATAL') from exc
        object.__setattr__(self, 'level', level)
        if not isinstance(self.ttl, (int, float)) or isinstance(self.ttl, bool):
            raise TypeError('Alert ttl must be a number')
        ttl = float(self.ttl)
        if math.isnan(ttl) or ttl < -1.0:
            raise ValueError('Alert ttl must be -1, zero, or a positive number')
        object.__setattr__(self, 'ttl', ttl)
        if not isinstance(self.msg, str):
            raise TypeError('Alert msg must be a string')
        if not isinstance(self.meta, dict):
            raise TypeError('Alert meta must be a dictionary')
        try:
            serialized = json.dumps(self.meta, allow_nan=False)
            metadata = json.loads(serialized)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError('Alert meta must contain only JSON-compatible values') from exc
        if not isinstance(metadata, dict):
            raise ValueError('Alert meta must deserialize to a dictionary')
        # Keep the stored dictionary independent from the caller's dictionary.
        # This prevents later caller changes from silently changing a raised alert.
        object.__setattr__(self, 'meta', metadata)
