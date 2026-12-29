from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

import yaml
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    OpaqueFunction,
)
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare

from orchestration.node_config import parse_node_config


def _launch_manager(context: Any) -> list[Any]:
    config_path = LaunchConfiguration("controller_config_file").perform(context)
    config_name = LaunchConfiguration("controller_config_name").perform(context)
    plugin_dirs_arg = LaunchConfiguration("plugin_dirs").perform(context)
    strict_mode_arg = LaunchConfiguration("strict_mode").perform(context).lower()
    operation_timeout = float(
        LaunchConfiguration('controller_operation_timeout').perform(context)
    )
    managed_nodes_json = LaunchConfiguration(
        "managed_nodes_json"
    ).perform(context)

    if strict_mode_arg not in {"true", "false"}:
        raise ValueError("strict_mode must be 'true' or 'false'")
    if operation_timeout < 0:
        raise ValueError('controller_operation_timeout cannot be negative')

    node_configs = parse_node_config(json.loads(managed_nodes_json))
    try:
        hardware_manager_config = node_configs["hardware_manager"]
    except KeyError as exc:
        raise ValueError(
            "Managed-node table must define 'hardware_manager'"
        ) from exc

    with open(config_path, encoding="utf-8") as config_file:
        config: Any = yaml.safe_load(config_file)
    if not isinstance(config, Mapping):
        raise ValueError(f"Controller config '{config_path}' must be a mapping")

    selected_config = config_name or config.get("default_config")
    if not isinstance(selected_config, str) or not selected_config:
        raise ValueError(
            "controller_config_name must be set or config must define "
            "a string 'default_config'"
        )

    controller_paths = config.get(selected_config)
    if not isinstance(controller_paths, list) or not all(
        isinstance(path, str) and path for path in controller_paths
    ):
        raise ValueError(
            f"Configuration '{selected_config}' must be a list of controller paths"
        )

    plugin_dirs = [
        path.strip()
        for path in plugin_dirs_arg.split(os.pathsep)
        if path.strip()
    ]
    hardware_manager = Node(
        package="hardware_mng",
        executable="hardware_mng",
        name="hardware_manager",
        output="screen",
        respawn=hardware_manager_config.respawn,
        respawn_delay=hardware_manager_config.respawn_delay,
        respawn_max_retries=hardware_manager_config.respawn_max_retries,
        parameters=[
            {
                "controller_paths": controller_paths,
                "plugin_dirs": plugin_dirs,
                "strict_mode": strict_mode_arg == "true",
                'controller_operation_timeout': operation_timeout,
            }
        ],
    )
    return [
        hardware_manager,
    ]


def generate_launch_description() -> LaunchDescription:
    config_file_default = PathJoinSubstitution(
        [FindPackageShare("hardware_mng"), "config", "hw_configs.yaml"]
    )
    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "controller_config_file",
                default_value=config_file_default,
                description="YAML controller configurations file",
            ),
            DeclareLaunchArgument(
                "controller_config_name",
                default_value="",
                description="Named controller configuration; defaults from YAML",
            ),
            DeclareLaunchArgument(
                "plugin_dirs",
                default_value="",
                description="Colon-separated plugin import directories",
            ),
            DeclareLaunchArgument(
                "strict_mode",
                default_value="false",
                description="Fail node initialization if any controller plugin fails",
            ),
            DeclareLaunchArgument(
                'controller_operation_timeout',
                default_value="10.0",
                description=(
                    'Seconds to wait for controller lifecycle state '
                    'reconciliation and runner shutdown'
                ),
            ),
            OpaqueFunction(function=_launch_manager),
        ]
    )