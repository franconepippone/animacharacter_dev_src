import json
from typing import Any

from launch import LaunchDescription
from launch.actions import OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

from orchestration.node_config import ManagedNodeConfig, parse_node_config


def _session_nodes(context: Any) -> list[Node]:
    """Create the session processes using their shared launch policy entries."""
    config_json = LaunchConfiguration("managed_nodes_json").perform(context)
    node_configs = parse_node_config(json.loads(config_json))

    try:
        manager_config = node_configs["session_manager"]
        connection_config = node_configs["session_connection_server"]
    except KeyError as exc:
        raise ValueError(
            f"Managed-node table is missing required entry '{exc.args[0]}'"
        ) from exc

    return [
        _node_for_config("session_mng", "session_mng", manager_config),
        _node_for_config(
            "session_mng",
            "connection_listener",
            connection_config,
        ),
    ]


def _node_for_config(
    package: str,
    executable: str,
    config: ManagedNodeConfig,
) -> Node:
    """Apply the config entry's process name and respawn policy to a launch node."""
    return Node(
        package=package,
        executable=executable,
        name=config.node_name,
        respawn=config.respawn,
        respawn_delay=config.respawn_delay,
        respawn_max_retries=config.respawn_max_retries,
    )


def generate_launch_description() -> LaunchDescription:
    """Create session nodes after the parent launch passes the managed-node table."""
    return LaunchDescription([OpaqueFunction(function=_session_nodes)])
