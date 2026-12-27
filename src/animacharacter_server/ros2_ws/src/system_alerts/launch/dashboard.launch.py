from launch import LaunchDescription  # type: ignore[attr-defined]
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description() -> LaunchDescription:
    """Create launch arguments and start the alert dashboard node."""
    return LaunchDescription([
        DeclareLaunchArgument('topic', default_value='/system_alerts'),
        DeclareLaunchArgument('host', default_value='0.0.0.0'),
        DeclareLaunchArgument('port', default_value='8080'),
        DeclareLaunchArgument('enable_publisher', default_value='true'),
        DeclareLaunchArgument('history_limit', default_value='500'),
        Node(
            package='system_alerts',
            executable='alert_dashboard',
            name='alert_dashboard',
            output='screen',
            parameters=[{
                'topic': LaunchConfiguration('topic'),
                'host': LaunchConfiguration('host'),
                'port': LaunchConfiguration('port'),
                'enable_publisher': LaunchConfiguration('enable_publisher'),
                'history_limit': LaunchConfiguration('history_limit'),
            }],
        ),
    ])
