"""Launch the outbound TCP alert broadcaster node."""

from launch import LaunchDescription  # type: ignore[attr-defined]
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description() -> LaunchDescription:
    """Declare TCP parameters and start the broadcaster executable."""
    return LaunchDescription([
        DeclareLaunchArgument('topic', default_value='/system_alerts'),
        DeclareLaunchArgument('tcp_host', default_value='0.0.0.0'),
        DeclareLaunchArgument('tcp_port', default_value='9101'),
        DeclareLaunchArgument('tcp_queue_size', default_value='1000'),
        DeclareLaunchArgument('log_level', default_value='info'),
        Node(
            package='system_alerts',
            executable='alert_broadcaster',
            name='alert_broadcaster',
            output='screen',
            arguments=['--ros-args', '--log-level', LaunchConfiguration('log_level')],
            parameters=[{
                'topic': LaunchConfiguration('topic'),
                'tcp_host': LaunchConfiguration('tcp_host'),
                'tcp_port': LaunchConfiguration('tcp_port'),
                'tcp_queue_size': LaunchConfiguration(
                    'tcp_queue_size'
                ),
            }],
        ),
    ])
