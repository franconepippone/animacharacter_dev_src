"""ROS 2 node that hosts the system alert web dashboard."""

from __future__ import annotations

import os

import rclpy
from rclpy.node import Node

from .dashboard_app import AlertDashboardServer
from .dashboard_state import DashboardState
from ...listener import AlertListener
from ...publisher import AlertPublisher


class AlertDashboardNode(Node):
    """
    Listen to alerts and host a live browser dashboard.

    The node creates an `AlertListener` for live topic traffic. It creates an
    `AlertPublisher` only when `enable_publisher` is true, using the same
    topic, so the optional publisher panel is wired directly to ROS.
    """

    def __init__(self) -> None:
        """Declare parameters and start dashboard components."""
        super().__init__('alert_dashboard')

        self.declare_parameter('topic', '/system_alerts')
        self.declare_parameter('host', '0.0.0.0')
        self.declare_parameter('port', 8080)
        self.declare_parameter('enable_publisher', True)
        self.declare_parameter('history_limit', 500)

        topic = str(self.get_parameter('topic').value)
        host = str(self.get_parameter('host').value)
        port = int(self.get_parameter('port').value)
        enable_publisher = bool(self.get_parameter('enable_publisher').value)
        history_limit = int(self.get_parameter('history_limit').value)

        self.state = DashboardState(
            history_limit=history_limit,
            logger=self.get_logger(),
        )
        self.listener = AlertListener(
            self,
            callback=self.state.handle_event,
            topic=topic,
        )
        self.publisher = (
            AlertPublisher(self, topic=topic)
            if enable_publisher
            else None
        )
        self.dashboard = AlertDashboardServer(
            state=self.state,
            publisher=self.publisher,
            host=host,
            port=port,
            ros_info={
                'ros_distro': os.environ.get('ROS_DISTRO', 'unknown'),
                'domain_id': os.environ.get('ROS_DOMAIN_ID', '0'),
                'node_name': self.get_name(),
                'topic': topic,
            },
            logger=self.get_logger(),
        )
        self.dashboard.start()

        self.get_logger().info(
            f'Alert dashboard listening on {topic} and hosted at '
            f'http://{host}:{port}'
        )


def main(args: list[str] | None = None) -> None:
    """Start the dashboard ROS 2 node until it is shut down."""
    rclpy.init(args=args)
    node: AlertDashboardNode | None = None
    try:
        node = AlertDashboardNode()
        rclpy.spin(node)
    finally:
        if node is not None:
            node.listener.destroy()
            node.destroy_node()
        rclpy.shutdown()
