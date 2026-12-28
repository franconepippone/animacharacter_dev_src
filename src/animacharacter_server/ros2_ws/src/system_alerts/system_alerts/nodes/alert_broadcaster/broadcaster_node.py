"""ROS 2 node that forwards alert events to outbound broadcasters."""

from __future__ import annotations

import json
import time

import rclpy
from rclpy.node import Node

from ...alert import Alert, Event, Level
from ...broadcasters import AlertBroadcaster, TcpAlertBroadcaster
from ...listener import AlertListener


def encode_alert_event(event: Event, alert: Alert) -> str:
    """Encode one listener event as a flat JSONL record."""
    payload = {
        'event': event.name,
        'timestamp_ns': time.time_ns(),
        'id': alert.id,
        'level': Level(alert.level).name,
        'ttl': float(alert.ttl),
        'msg': alert.msg,
        'meta': alert.meta,
    }
    try:
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(',', ':'),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            'Alert event cannot be encoded as JSONL'
        ) from exc


class AlertBroadcasterNode(Node):
    """Listen to alerts and broadcast flat JSONL events outside ROS 2."""

    def __init__(
        self,
        broadcaster: AlertBroadcaster | None = None,
    ) -> None:
        """Declare parameters, create the listener, and start the transport."""
        super().__init__('alert_broadcaster')

        self.declare_parameter('topic', '/system_alerts')
        self.declare_parameter('tcp_host', '0.0.0.0')
        self.declare_parameter('tcp_port', 9101)
        self.declare_parameter('tcp_queue_size', 1000)

        topic = str(self.get_parameter('topic').value)
        tcp_host = str(self.get_parameter('tcp_host').value)
        tcp_port = int(self.get_parameter('tcp_port').value)
        tcp_queue_size = int(
            self.get_parameter('tcp_queue_size').value
        )

        self.broadcaster = broadcaster or TcpAlertBroadcaster(
            host=tcp_host,
            port=tcp_port,
            queue_size=tcp_queue_size,
        )
        self.listener = AlertListener(
            self,
            callback=self._handle_alert_event,
            topic=topic,
        )
        self.broadcaster.start()
        self._stopped = False

        self.get_logger().info(
            f'Alert broadcaster listening on {topic}'
        )

    def _handle_alert_event(self, event: Event, alert: Alert) -> None:
        """Encode one listener event and enqueue it for outbound transport."""
        jsonl_message = encode_alert_event(event, alert)
        self.broadcaster.broadcast(jsonl_message)

    def stop(self) -> None:
        """Stop listener and outbound transport once."""
        if self._stopped:
            return
        self._stopped = True
        self.listener.destroy()
        self.broadcaster.stop()


def main(args: list[str] | None = None) -> None:
    """Start the alert broadcaster node until shutdown."""
    rclpy.init(args=args)
    node: AlertBroadcasterNode | None = None
    try:
        node = AlertBroadcasterNode()
        rclpy.spin(node)
    finally:
        if node is not None:
            node.stop()
            node.destroy_node()
        rclpy.shutdown()
