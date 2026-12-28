"""Dashboard-only state for active alerts and recent alert events."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import threading
import time

from typing import Any

from ...alert import Alert, Event, Level


@dataclass(frozen=True, slots=True)
class ActiveAlert:
    """One active listener alert and the local information used by the UI."""

    alert: Alert
    received_at: datetime
    received_at_ns: int
    expires_at_monotonic: float | None


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One timestamped alert event displayed in the dashboard history."""

    event: Event
    alert: Alert
    timestamp: datetime
    timestamp_ns: int


class DashboardState:
    """Own the active table and bounded history used by all dashboard browsers."""

    def __init__(
        self,
        history_limit: int = 500,
        logger: Any = None,
    ) -> None:
        """
        Create empty dashboard state.

        ``history_limit`` prevents the browser and server from retaining an
        unlimited event log. A non-positive limit is rejected.
        """
        if not isinstance(history_limit, int):
            raise TypeError('history_limit must be an integer')
        if history_limit <= 0:
            raise ValueError('history_limit must be positive')
        self.history_limit = history_limit
        self._logger = logger
        self._lock = threading.Lock()
        self._active: dict[str, ActiveAlert] = {}
        self._history: deque[HistoryEntry] = deque(maxlen=history_limit)

    def handle_event(self, event: Event, alert: Alert) -> None:
        """Apply a listener event and add a timestamped history entry."""
        if not isinstance(event, Event):
            raise TypeError('event must be an Event')
        if not isinstance(alert, Alert):
            raise TypeError('alert must be an Alert')

        now_wall = datetime.now()
        now_ns = time.time_ns()
        if self._logger is not None:
            self._logger.debug(
                f'DashboardState received event={event.name}: id={alert.id}, '
                f'level={Level(alert.level).name}, ttl={alert.ttl}, msg={alert.msg}, '
                f'meta={alert.meta}, timestamp_ns={now_ns}'
            )
        with self._lock:
            self._history.append(
                HistoryEntry(event, alert, now_wall, now_ns)
            )

            if event in (Event.RAISE, Event.UPDATE):
                if alert.ttl == 0.0:
                    self._active.pop(alert.id, None)
                else:
                    expires_at = (
                        None
                        if alert.ttl == -1.0
                        else time.monotonic() + alert.ttl
                    )
                    self._active[alert.id] = ActiveAlert(
                        alert=alert,
                        received_at=now_wall,
                        received_at_ns=now_ns,
                        expires_at_monotonic=expires_at,
                    )
            elif event in (Event.CLEAR, Event.EXPIRED):
                self._active.pop(alert.id, None)
        if self._logger is not None:
            self._logger.debug(
                f'DashboardState applied event={event.name}: id={alert.id}, '
                f'history_count={len(self._history)}, '
                f'active_count={len(self._active)}'
            )

    def get_active(self) -> tuple[ActiveAlert, ...]:
        """Return active alerts as a stable snapshot."""
        with self._lock:
            return tuple(self._active.values())

    def get_history(self) -> tuple[HistoryEntry, ...]:
        """Return history entries oldest to newest."""
        with self._lock:
            return tuple(self._history)

    def get_active_signature(self) -> tuple[object, ...]:
        """Return fields that affect the browser's active-alert card layout."""
        with self._lock:
            return tuple(
                (
                    record.alert.id,
                    record.alert.level,
                    record.alert.ttl,
                    record.alert.msg,
                    record.alert.meta,
                    record.received_at,
                )
                for record in self._active.values()
            )
