from __future__ import annotations

import json

from interfaces.msg import AlertAction as RosAlertAction

from .alert import Alert, AlertAction


def to_ros_message(action: AlertAction, alert: Alert) -> RosAlertAction:
    """
    Convert an application action and alert to the wire message.

    The ROS message stores metadata as a JSON text string. It is serialized
    here, so Python callers can continue to use a normal JSON-like dictionary.
    """
    message = RosAlertAction()
    message.action = int(action)
    message.id = alert.id
    message.level = int(alert.level)
    message.ttl = float(alert.ttl)
    message.msg = alert.msg
    try:
        message.meta = json.dumps(alert.meta, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('Alert meta cannot be serialized as JSON') from exc
    return message


def from_ros_message(message: RosAlertAction) -> tuple[AlertAction, Alert]:
    """
    Convert the wire message back into a typed action and alert.

    Invalid action values and invalid metadata raise contract exceptions
    instead of silently accepting malformed DDS data.
    """
    try:
        action = AlertAction(message.action)
    except ValueError as exc:
        raise ValueError(f'Unsupported alert action value: {message.action}') from exc
    try:
        metadata = json.loads(message.meta)
    except json.JSONDecodeError as exc:
        raise ValueError('ROS alert metadata is not valid JSON') from exc
    if not isinstance(metadata, dict):
        raise ValueError('ROS alert metadata must deserialize to a dictionary')
    # Revalidate and normalize the dictionary through Alert.__post_init__.
    alert = Alert(
        id=message.id,
        level=message.level,
        ttl=message.ttl,
        msg=message.msg,
        meta=metadata,
    )
    return action, alert
