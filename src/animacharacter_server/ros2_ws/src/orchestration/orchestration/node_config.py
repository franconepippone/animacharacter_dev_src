"""Validated configuration types for the supervisor's managed-node table."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import yaml


class NodeType(str, Enum):
    """Policy group used for startup and bond-loss decisions."""

    CORE = "CORE"
    NON_CORE = "NON_CORE"


@dataclass(frozen=True, slots=True)
class ManagedNodeConfig:
    """Per-node policy consumed by supervisor, bond manager, and launch files.

    Keeping ownership and timing values together lets a new managed process be
    declared once in the node table rather than branching on its name in code.
    """

    node_name: str
    ros_name: str
    type: NodeType
    bond_id: str
    bond_topic: str = "/supervisor_bonds"
    bond_timeout: float = 10.0
    lifecycle_timeout: float = 10.0
    lifecyclable: bool = True
    shutdown_timeout: float = 10.0
    respawn: bool = False
    respawn_delay: float = 1.0
    respawn_max_retries: int = -1

    def __post_init__(self) -> None:
        """Reject invalid identifiers and negative timeout/restart delays."""
        if not self.node_name:
            raise ValueError("node_name must not be empty")
        if not self.ros_name.startswith("/"):
            raise ValueError("ros_name must be fully qualified")
        if not self.bond_id:
            raise ValueError("bond_id must not be empty")
        for name in (
            "bond_timeout",
            "lifecycle_timeout",
            "shutdown_timeout",
            "respawn_delay",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")


def load_node_config(path: str | Path) -> dict[str, ManagedNodeConfig]:
    """Load and validate the supervisor's YAML table of managed processes.

    The returned mapping is keyed by the stable table key used internally;
    each value carries the ROS name and policies used during startup/teardown.
    """
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as stream:
        document: Any = yaml.safe_load(stream)

    return parse_node_config(document)


def parse_node_config(document: Any) -> dict[str, ManagedNodeConfig]:
    """Validate a parsed node-table document from YAML or a ROS parameter.

    Launch reads the installed YAML once, then serializes this table into a
    string parameter for the supervisor and child launch descriptions.
    """
    if not isinstance(document, Mapping):
        raise ValueError("Node configuration must be a mapping")

    raw_nodes = document.get("nodes")
    if not isinstance(raw_nodes, Mapping):
        raise ValueError("Node configuration must contain a 'nodes' mapping")

    result: dict[str, ManagedNodeConfig] = {}
    for key, raw in raw_nodes.items():
        if not isinstance(key, str) or not isinstance(raw, Mapping):
            raise ValueError("Each node entry must have a string name and mapping value")
        try:
            node_type = NodeType(str(raw.get("type", "NON_CORE")).upper())
        except ValueError as exc:
            raise ValueError(f"Invalid type for node '{key}'") from exc

        respawn = raw.get("respawn", node_type == NodeType.NON_CORE)
        if not isinstance(respawn, bool):
            raise ValueError(f"respawn for node '{key}' must be a boolean")

        result[key] = ManagedNodeConfig(
            node_name=str(raw["node_name"]),
            ros_name=str(raw["ros_name"]),
            type=node_type,
            bond_id=str(raw["bond_id"]),
            bond_topic=str(raw.get("bond_topic", "/supervisor_bonds")),
            bond_timeout=float(raw.get("bond_timeout", 10.0)),
            lifecycle_timeout=float(raw.get("lifecycle_timeout", 10.0)),
            lifecyclable=bool(raw.get("lifecyclable", True)),
            shutdown_timeout=float(raw.get("shutdown_timeout", 10.0)),
            respawn=respawn,
            respawn_delay=float(raw.get("respawn_delay", 1.0)),
            respawn_max_retries=int(raw.get("respawn_max_retries", -1)),
        )
    if not result:
        raise ValueError("Node configuration must define at least one node")
    return result
