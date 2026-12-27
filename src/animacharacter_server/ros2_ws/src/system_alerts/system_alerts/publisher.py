from __future__ import annotations

import time
from typing import overload

from interfaces.msg import AlertAction as RosAlertAction

from rclpy.node import Node

from .alert import Alert, AlertAction, JsonDict, Level
from .transport import to_ros_message


class AlertPublisher:
    """
    Publish alert actions over one ROS 2 topic.

    A publisher keeps a small local template registry and local knowledge of
    which alerts it has raised. Nodes that publish alerts create one publisher
    and call ``register_alert`` for templates they want to address by id.
    ``raise_alert`` sends a raise action for a new id and an update action for
    an id that is already active. ``clear`` explicitly removes an active alert.

    The publisher itself does not keep alert expiry state: listeners derive
    expiry locally from the TTL in every received raise or update action.
    """

    def __init__(
        self,
        node: Node,
        topic: str = '/system_alerts',
        qos_depth: int = 10,
    ) -> None:
        """Create a publisher for ``topic`` owned by ``node``."""
        self.node = node
        self.topic = topic
        self._publisher = node.create_publisher(RosAlertAction, topic, qos_depth)
        self._registered: dict[str, Alert] = {}
        self._active_ids: set[str] = set()
        self._last_raise: dict[str, float] = {}

    def register_alert(self, alert: Alert) -> None:
        """
        Store an alert template under its id.

        The stored template is the source of ttl, level, message, and metadata
        defaults when ``raise_alert`` later receives only that id.
        """
        if not isinstance(alert, Alert):
            raise TypeError('alert must be an Alert')
        self._registered[alert.id] = alert

    def unregister_alert(self, alert_id: str) -> None:
        """Remove a registered template and reject unknown ids."""
        if not isinstance(alert_id, str):
            raise TypeError('alert_id must be a string')
        if alert_id not in self._registered:
            raise KeyError(f"Alert '{alert_id}' is not registered")
        del self._registered[alert_id]

    @overload
    def raise_alert(
        self,
        alert: Alert,
        rate_limit: float = 0.0,
        *,
        ttl: float | None = None,
        level: Level | int | None = None,
        msg: str | None = None,
        meta: JsonDict | None = None,
    ) -> bool:
        ...

    @overload
    def raise_alert(
        self,
        alert: str,
        rate_limit: float = 0.0,
        *,
        ttl: float | None = None,
        level: Level | int | None = None,
        msg: str | None = None,
        meta: JsonDict | None = None,
    ) -> bool:
        ...

    def raise_alert(
        self,
        alert: Alert | str,
        rate_limit: float = 0.0,
        *,
        ttl: float | None = None,
        level: Level | int | None = None,
        msg: str | None = None,
        meta: JsonDict | None = None,
    ) -> bool:
        """
        Raise or update an alert.

        ``rate_limit`` is the minimum number of seconds between published calls
        for the same alert id. ``0`` disables limiting. Optional keyword fields
        create a temporary override; they do not modify the registered template.
        Returns ``True`` when the action is published and ``False`` when it is
        suppressed by rate limiting.
        """
        if not isinstance(rate_limit, (int, float)) or isinstance(rate_limit, bool):
            raise TypeError('rate_limit must be a number')
        rate_limit = float(rate_limit)
        if rate_limit < 0.0 or rate_limit != rate_limit:
            raise ValueError('rate_limit must be zero or a positive number')

        if isinstance(alert, str):
            if alert not in self._registered:
                raise KeyError(f"Alert '{alert}' is not registered")
            resolved = self._registered[alert]
            alert_id = alert
        elif isinstance(alert, Alert):
            resolved = alert
            alert_id = alert.id
        else:
            raise TypeError('alert must be an Alert or alert id string')

        resolved = Alert(
            id=resolved.id,
            level=resolved.level if level is None else Level(level),
            ttl=resolved.ttl if ttl is None else ttl,
            msg=resolved.msg if msg is None else msg,
            meta=resolved.meta if meta is None else meta,
        )

        now = time.monotonic()
        last = self._last_raise.get(alert_id)
        if last is not None and rate_limit > 0.0 and now - last < rate_limit:
            return False

        action = AlertAction.UPDATE if alert_id in self._active_ids else AlertAction.RAISE
        self._publisher.publish(to_ros_message(action, resolved))
        self._last_raise[alert_id] = now
        if resolved.ttl == 0.0:
            self._active_ids.discard(alert_id)
        else:
            self._active_ids.add(alert_id)
        return True

    def raise_(
        self,
        alert: Alert | str,
        rate_limit: float = 0.0,
        *,
        ttl: float | None = None,
        level: Level | int | None = None,
        msg: str | None = None,
        meta: JsonDict | None = None,
    ) -> bool:
        """
        Python-friendly spelling of ``raise_alert``.

        The word ``raise`` is reserved by Python, so this method has a trailing
        underscore while retaining exactly the same behavior and arguments.
        """
        return self.raise_alert(
            alert,
            rate_limit,
            ttl=ttl,
            level=level,
            msg=msg,
            meta=meta,
        )

    @overload
    def clear(self, alert: Alert) -> None:
        ...

    @overload
    def clear(self, alert: str) -> None:
        ...

    def clear(self, alert: Alert | str) -> None:
        """Publish a clear action for an alert."""
        if isinstance(alert, str):
            if not alert:
                raise ValueError('alert_id must be a non-empty string')
            resolved = self._registered.get(alert)
            if resolved is None:
                resolved = Alert(id=alert)
        elif isinstance(alert, Alert):
            resolved = alert
        else:
            raise TypeError('alert must be an Alert or alert id string')

        self._publisher.publish(to_ros_message(AlertAction.CLEAR, resolved))
        self._active_ids.discard(resolved.id)
