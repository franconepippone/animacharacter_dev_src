"""ROS 2 node that forwards alert events to outbound broadcasters."""

from __future__ import annotations

import json
import time

import rclpy
from rclpy.node import Node

from .broadcasters import AlertBroadcaster, TcpAlertBroadcaster
from ...alert import Alert, Event, Level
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
            logger=self.get_logger(),
        )
        self.listener = AlertListener(
            self,
            callback=self._handle_alert_event,
            topic=topic,
        )
        self.get_logger().debug(
            f'Alert broadcaster node parameters: topic={topic}, '
            f'tcp_host={tcp_host}, tcp_port={tcp_port}, '
            f'tcp_queue_size={tcp_queue_size}'
        )
        self.broadcaster.start()
        self._stopped = False

        self.get_logger().info(
            f'Alert broadcaster listening on {topic}'
        )

    def _handle_alert_event(self, event: Event, alert: Alert) -> None:
        """Encode one listener event and enqueue it for outbound transport."""
        self.get_logger().debug(
            f'Alert broadcaster listener event: event={event.name}, '
            f'id={alert.id}, level={Level(alert.level).name}, ttl={alert.ttl}, '
            f'msg={alert.msg}, meta={alert.meta}'
        )
        jsonl_message = encode_alert_event(event, alert)
        try:
            self.broadcaster.broadcast(jsonl_message)
            self.get_logger().debug(
                f'Alert broadcaster enqueued JSONL: event={event.name}, '
                f'id={alert.id}, bytes={len(jsonl_message.encode("utf-8"))}'
            )
        except Exception as exc:
            self.get_logger().error(
                f'Alert broadcaster enqueue failed: event={event.name}, '
                f'id={alert.id}, error={exc}'
            )
            raise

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
