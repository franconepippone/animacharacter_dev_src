import json
import os
from dataclasses import asdict

from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    EmitEvent,
    IncludeLaunchDescription,
    LogInfo,
    RegisterEventHandler,
    TimerAction,
)
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch_ros.actions import Node
from launch.launch_description_sources import PythonLaunchDescriptionSource
from ament_index_python.packages import get_package_share_directory

from orchestration.node_config import load_node_config


def generate_launch_description():
    """Resolve the node table once and pass it to supervisor and child launches."""
    pkg_path = get_package_share_directory("orchestration")
    node_config_path = os.path.join(pkg_path, "config", "nodes.yaml")
    node_configs = load_node_config(node_config_path)
    managed_nodes_json = json.dumps(
        {"nodes": {name: asdict(config) for name, config in node_configs.items()}}
    )
    
    supervisor_node = Node(
        package="orchestration",
        executable="supervisor_node",
        name="supervisor",
        parameters=[{"managed_nodes_json": managed_nodes_json}],
    )

    shutdown_guard_time = 3.0
    supervisor_die_handler = RegisterEventHandler(
        OnProcessExit(
            target_action=supervisor_node,
            on_exit=[
                LogInfo(
                    msg=(
                        "Supervisor process exited, issuing a global shutdown "
                        f"in {shutdown_guard_time} seconds"
                    )
                ),
                TimerAction(
                    period=shutdown_guard_time,
                    actions=[EmitEvent(event=Shutdown(reason="Supervisor exited"))],
                ),
            ]
        )
    )

    core_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(pkg_path, "launch", "core.launch.py")
        ),
        launch_arguments={"managed_nodes_json": managed_nodes_json}.items(),
    )
    
    monitor_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(pkg_path, "launch", "monitor.launch.py")
        )
    )

    diagnostics_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(pkg_path, "launch", "diagnostics.launch.py")
        )
    )

    delayed_managed_nodes = TimerAction(
        period=3.0,
        actions=[
            diagnostics_launch,
            core_launch,
            monitor_launch,
        ],
    )

    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "managed_nodes_json",
                default_value=managed_nodes_json,
                description="Validated managed-node table loaded from nodes.yaml",
            ),
            supervisor_node,
            delayed_managed_nodes,
            supervisor_die_handler,
        ]
    )