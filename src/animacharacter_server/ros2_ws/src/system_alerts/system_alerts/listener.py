from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable

from interfaces.msg import AlertAction as RosAlertAction

from rclpy.node import Node
from rclpy.timer import Timer

from .alert import Alert, AlertAction, Event
from .transport import from_ros_message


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
    application events. Raise actions add alerts, update actions replace alert
    data and restart their ttl, clear actions remove them explicitly, and
    expiration is derived locally without another ROS message. TTL zero alerts
    produce RAISE followed by EXPIRED and are never added as active alerts.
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
        self.callback = callback
        self._active: dict[str, Alert] = {}
        self._deadlines: dict[str, float] = {}
        self._expiry_timer: Timer | None = None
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
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None
        self.node.destroy_subscription(self._subscription)

    def _handle_action(self, message: RosAlertAction) -> None:
        """Apply one message received from the ROS 2 subscription."""
        action, alert = from_ros_message(message)
        if action == AlertAction.RAISE:
            self._active.pop(alert.id, None)
            self._deadlines.pop(alert.id, None)
            self._deliver(Event.RAISE, alert)
            self._apply_lifetime(alert)
        elif action == AlertAction.UPDATE:
            self._deliver(Event.UPDATE, alert)
            self._active.pop(alert.id, None)
            self._deadlines.pop(alert.id, None)
            self._apply_lifetime(alert)
        elif action == AlertAction.CLEAR:
            if alert.id in self._active:
                self._active.pop(alert.id)
                self._deadlines.pop(alert.id)
                self._deliver(Event.CLEAR, alert)
                self._schedule_next_expiry()
        else:
            raise RuntimeError(f'Unsupported alert action: {action}')

    def _apply_lifetime(self, alert: Alert) -> None:
        """Start or finish the local lifetime belonging to ``alert``."""
        if alert.ttl == -1.0:
            self._active[alert.id] = alert
            self._schedule_next_expiry()
        elif alert.ttl > 0.0:
            self._active[alert.id] = alert
            self._deadlines[alert.id] = time.monotonic() + alert.ttl
            self._schedule_next_expiry()
        else:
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
            self._deliver(Event.EXPIRED, alert)
        self._schedule_next_expiry()

    def _schedule_next_expiry(self) -> None:
        """Replace the timer with a timer for the nearest remaining deadline."""
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None
        if not self._deadlines:
            return
        delay = max(
            0.0,
            min(self._deadlines.values()) - time.monotonic(),
        )
        self._expiry_timer = self.node.create_timer(delay, self._on_expiry_timer)

    def _on_expiry_timer(self) -> None:
        """Handle the timer callback and expire any alerts it reached."""
        self._expiry_timer = None
        self._expire_due()

    def _deliver(self, event: Event, alert: Alert) -> None:
        """Deliver an event only when a callback was configured."""
        if self.callback is not None:
            self.callback(event, alert)
