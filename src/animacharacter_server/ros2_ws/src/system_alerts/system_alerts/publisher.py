from __future__ import annotations

import time
from typing import Any, overload

from interfaces.msg import AlertAction as RosAlertAction

from rclpy.node import Node

from .alert import Alert, AlertAction, JsonDict, Level
from .transport import to_ros_message


class _NullPublisherLogger:
    """Minimal logger fallback for fake nodes and unit tests."""

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


class AlertPublisher:
    """
    Publish alert actions over one ROS 2 topic.

    A publisher keeps a small local template registry and local knowledge of
    which alerts it has raised. Nodes that publish alerts create one publisher
    and call ``register_alert`` for templates they want to address by id.
    ``raise_alert`` always publishes a raise action. The listener decides whether
    that means a new raise or an update by checking whether the id is already
    active. ``clear`` explicitly removes an active alert.

    The publisher itself does not keep alert expiry state: listeners derive
    expiry locally from the TTL in every received alert action.
    """

    def __init__(
        self,
        node: Node,
        topic: str = '/system_alerts',
        qos_depth: int = 10,
        logger: Any = None,
    ) -> None:
        """Create a publisher for ``topic`` owned by ``node``."""
        self.node = node
        self.topic = topic
        self._logger = logger
        if self._logger is None:
            self._logger = (
                node.get_logger()
                if hasattr(node, 'get_logger')
                else _NullPublisherLogger()
            )
        self._logger.debug(
            f'AlertPublisher initialized: topic={topic}, qos_depth={qos_depth}'
        )
        self._publisher = node.create_publisher(RosAlertAction, topic, qos_depth)
        self._registered: dict[str, Alert] = {}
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
        self._logger.debug(
            f'AlertPublisher registered template: id={alert.id}, '
            f'level={Level(alert.level).name}, ttl={alert.ttl}, '
            f'msg={alert.msg}'
        )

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
            self._logger.debug(
                f'AlertPublisher raise rate-limited: id={alert_id}, '
                f'rate_limit={rate_limit}, elapsed={now - last:.6f}'
            )
            return False

        self._logger.debug(
            f'AlertPublisher publishing RAISE: id={alert_id}, '
            f'level={Level(resolved.level).name}, ttl={resolved.ttl}, '
            f'msg={resolved.msg}, meta={resolved.meta}'
        )
        self._publisher.publish(to_ros_message(AlertAction.RAISE, resolved))
        self._last_raise[alert_id] = now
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

        self._logger.debug(
            f'AlertPublisher publishing CLEAR: id={resolved.id}, '
            f'level={Level(resolved.level).name}, ttl={resolved.ttl}'
        )
        self._publisher.publish(to_ros_message(AlertAction.CLEAR, resolved))
