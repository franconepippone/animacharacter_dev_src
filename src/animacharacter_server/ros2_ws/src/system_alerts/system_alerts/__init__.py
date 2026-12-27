"""
Publish and listen for system alerts over one ROS 2 topic.

The package does not provide client/server state authority. Each node can
create ``AlertPublisher``, ``AlertListener``, or both. Publishers send alert
actions; listeners maintain active alert state and derive expiration events.
"""

from .alert import Alert, AlertAction, Event, JsonDict, JsonScalar, JsonValue, Level
from .listener import AlertListener, AlertStatus
from .publisher import AlertPublisher

__all__ = [
    'Alert',
    'AlertAction',
    'AlertListener',
    'AlertPublisher',
    'AlertStatus',
    'Event',
    'JsonDict',
    'JsonScalar',
    'JsonValue',
    'Level',
]
