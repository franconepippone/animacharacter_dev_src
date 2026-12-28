from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable

from interfaces.msg import AlertAction as RosAlertAction

from rclpy.node import Node
from rclpy.timer import Timer

from .alert import Alert, AlertAction, Event, Level
from .transport import from_ros_message


class _NullListenerLogger:
    """Minimal logger fallback for fake nodes and unit tests."""

    def debug(self, message: str) -> None:
        pass


@dataclass(frozen=True, slots=True)
class AlertStatus:
    """
    A listener-side snapshot of an active alert.

    ``expires_at`` uses ``time.monotonic`` and is ``None`` for alerts with an
    infinite ttl. It is diagnostic state for callers; listeners use the same
    deadline internally to schedule expiration.
    """

    alert: Alert
    expires_at: float | None


class AlertListener:
    """
    Listen for alert actions and keep a local table of active alerts.

    The listener subscribes to one alert topic and converts DDS actions into
    application events. Every raise action is compared with the local active
    table: a new id becomes RAISE, while an existing id becomes UPDATE. Clear
    actions remove alerts explicitly, and expiration is derived locally without
    another ROS message. TTL zero alerts produce RAISE or UPDATE followed by
    EXPIRED and are never retained as active alerts.
    """

    def __init__(
        self,
        node: Node,
        callback: Callable[[Event, Alert], None] | None = None,
        topic: str = '/system_alerts',
        qos_depth: int = 10,
    ) -> None:
        """Create a subscription and optional event callback."""
        if callback is not None and not callable(callback):
            raise TypeError('callback must be callable')
        self.node = node
        self.topic = topic
        self._logger: Any = (
            node.get_logger()
            if hasattr(node, 'get_logger')
            else _NullListenerLogger()
        )
        self.callback = callback
        self._active: dict[str, Alert] = {}
        self._deadlines: dict[str, float] = {}
        self._expiry_timer: Timer | None = None
        self._expiry_deadline_monotonic: float | None = None
        self._subscription = node.create_subscription(
            RosAlertAction,
            topic,
            self._handle_action,
            qos_depth,
        )

    def set_callback(self, callback: Callable[[Event, Alert], None]) -> None:
        """Set or replace the listener callback."""
        if not callable(callback):
            raise TypeError('callback must be callable')
        self.callback = callback

    def get_active_alerts_table(self) -> dict[str, Alert]:
        """Return a copy of the active alert table."""
        self._expire_due()
        return dict(self._active)

    def get_active_alerts(self) -> tuple[Alert, ...]:
        """Return active alerts as a tuple."""
        self._expire_due()
        return tuple(self._active.values())

    def get_active_statuses(self) -> dict[str, AlertStatus]:
        """Return active alerts with their local monotonic expiry timestamps."""
        self._expire_due()
        return {
            alert_id: AlertStatus(
                alert=alert,
                expires_at=self._deadlines.get(alert_id),
            )
            for alert_id, alert in self._active.items()
        }

    def is_alert_active(self, alert_id: str) -> bool:
        """Return whether an alert is active."""
        if not isinstance(alert_id, str):
            raise TypeError('alert_id must be a string')
        self._expire_due()
        return alert_id in self._active

    def get_alert(self, alert_id: str) -> Alert | None:
        """Return an active alert by id, or None when it is inactive."""
        if not isinstance(alert_id, str):
            raise TypeError('alert_id must be a string')
        self._expire_due()
        return self._active.get(alert_id)

    def destroy(self) -> None:
        """Release the ROS subscription and scheduled expiration timer."""
        self._cancel_expiry_timer()
        self._expiry_deadline_monotonic = None
        self.node.destroy_subscription(self._subscription)

    def _cancel_expiry_timer(self) -> None:
        """Cancel and remove the listener-owned ROS expiry timer."""
        if self._expiry_timer is None:
            return
        timer = self._expiry_timer
        self._expiry_timer = None
        timer.cancel()
        self.node.destroy_timer(timer)

    def _handle_action(self, message: RosAlertAction) -> None:
        """Apply one message received from the ROS 2 subscription."""
        action, alert = from_ros_message(message)
        self._logger.debug(
            f'AlertListener received action={action.name}, id={alert.id}, '
            f'level={Level(alert.level).name}, ttl={alert.ttl}, msg={alert.msg}, '
            f'meta={alert.meta}, already_active={alert.id in self._active}'
        )
        if action == AlertAction.RAISE:
            if alert.id in self._active:
                self._deliver(Event.UPDATE, alert)
                self._logger.debug(
                    f'AlertListener derived UPDATE: id={alert.id}'
                )
            else:
                self._deliver(Event.RAISE, alert)
                self._logger.debug(
                    f'AlertListener derived RAISE: id={alert.id}'
                )
            self._active.pop(alert.id, None)
            self._deadlines.pop(alert.id, None)
            self._apply_lifetime(alert)
        elif action == AlertAction.CLEAR:
            if alert.id in self._active:
                self._active.pop(alert.id)
                self._deadlines.pop(alert.id, None)
                self._logger.debug(
                    f'AlertListener clear applied: id={alert.id}'
                )
                self._deliver(Event.CLEAR, alert)
                self._schedule_next_expiry()
            else:
                self._logger.debug(
                    f'AlertListener clear ignored: id={alert.id}, not active'
                )
        else:
            raise RuntimeError(f'Unsupported alert action: {action}')

    def _apply_lifetime(self, alert: Alert) -> None:
        """Start or finish the local lifetime belonging to ``alert``."""
        if alert.ttl == -1.0:
            self._active[alert.id] = alert
            self._logger.debug(
                f'AlertListener lifetime=infinite: id={alert.id}'
            )
            self._schedule_next_expiry()
        elif alert.ttl > 0.0:
            self._active[alert.id] = alert
            self._deadlines[alert.id] = time.monotonic() + alert.ttl
            self._logger.debug(
                f'AlertListener lifetime=positive: id={alert.id}, '
                f'ttl={alert.ttl}, deadline={self._deadlines[alert.id]}'
            )
            self._schedule_next_expiry()
        else:
            self._logger.debug(
                f'AlertListener lifetime=zero: id={alert.id}'
            )
            self._deliver(Event.EXPIRED, alert)

    def _expire_due(self) -> None:
        """Remove and report every alert whose local deadline has passed."""
        now = time.monotonic()
        expired = [
            alert_id
            for alert_id, deadline in self._deadlines.items()
            if deadline <= now
        ]
        for alert_id in expired:
            alert = self._active.pop(alert_id)
            self._deadlines.pop(alert_id)
            self._logger.debug(
                f'AlertListener expired: id={alert_id}, alert={alert}'
            )
            self._deliver(Event.EXPIRED, alert)
        self._schedule_next_expiry()

    def _schedule_next_expiry(self) -> None:
        """Replace the timer with a timer for the nearest remaining deadline."""
        if not self._deadlines:
            self._cancel_expiry_timer()
            self._expiry_deadline_monotonic = None
            return

        nearest_deadline = min(self._deadlines.values())
        now = time.monotonic()
        if (
            self._expiry_timer is not None
            and self._expiry_deadline_monotonic is not None
            and abs(self._expiry_deadline_monotonic - nearest_deadline) < 1e-9
        ):
            return

        self._cancel_expiry_timer()
        delay = max(0.0, nearest_deadline - now)
        self._expiry_deadline_monotonic = nearest_deadline
        self._logger.debug(
            f'AlertListener scheduled next expiry: delay={delay:.6f}, '
            f'deadline_count={len(self._deadlines)}'
        )
        self._expiry_timer = self.node.create_timer(delay, self._on_expiry_timer)

    def _on_expiry_timer(self) -> None:
        """Handle the timer callback and expire any alerts it reached."""
        timer = self._expiry_timer
        self._expiry_timer = None
        self._expiry_deadline_monotonic = None
        if timer is not None:
            timer.cancel()
            self.node.destroy_timer(timer)
        self._expire_due()

    def _deliver(self, event: Event, alert: Alert) -> None:
        """Deliver an event only when a callback was configured."""
        if self.callback is not None:
            self._logger.debug(
                f'AlertListener delivering event={event.name}: id={alert.id}'
            )
            self.callback(event, alert)
