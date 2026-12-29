from pathlib import Path

import pytest

from orchestration.node_config import NodeType, load_node_config


def test_loads_all_managed_node_fields():
    path = (
        Path(__file__).parents[1]
        / "config"
        / "nodes.yaml"
    )
    configs = load_node_config(path)

    assert set(configs) == {
        "hardware_manager",
        "session_manager",
        "session_connection_server",
    }
    assert configs["hardware_manager"].type == NodeType.CORE
    assert configs["hardware_manager"].bond_timeout == 40.0
    assert configs["session_connection_server"].type == NodeType.NON_CORE
    assert configs["session_connection_server"].lifecyclable is False


def test_rejects_unknown_node_type(tmp_path):
    path = tmp_path / "nodes.yaml"
    path.write_text(
        "nodes:\n"
        "  bad:\n"
        "    node_name: bad\n"
        "    ros_name: /bad\n"
        "    type: UNKNOWN\n"
        "    bond_id: bad_bond\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid type"):
        load_node_config(path)
