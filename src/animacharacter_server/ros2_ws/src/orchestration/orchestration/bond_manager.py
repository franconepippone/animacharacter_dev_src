"""Bond ownership and status tracking for supervisor-managed ROS processes."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from collections.abc import Callable

from bondpy.bondpy import Bond
from rclpy.duration import Duration
from rclpy.node import Node

from .node_config import ManagedNodeConfig


@dataclass(frozen=True, slots=True)
class BondStatus:
    """Snapshot of one configured peer's latest bond callbacks."""

    formed: bool
    broken: bool


class BondManager:
    """Own bondpy peers for all nodes listed in the supervisor's node table.

    The supervisor uses these bonds as its single process-health signal. The
    manager translates bond callbacks into status snapshots and policy
    callbacks; it does not decide whether a lost peer is fatal.
    """

    def __init__(
        self,
        node: Node,
        configs: dict[str, ManagedNodeConfig],
        on_formed: Callable[[ManagedNodeConfig], None] | None = None,
        on_broken: Callable[[ManagedNodeConfig], None] | None = None,
    ) -> None:
        """Create bond state and callbacks without starting network activity."""
        self.node = node
        self.configs = configs
        self.on_formed = on_formed
        self.on_broken = on_broken
        self._lock = Lock()
        self._formed: dict[str, bool] = {name: False for name in configs}
        self._broken: dict[str, bool] = {name: False for name in configs}
        self._bonds: dict[str, Bond] = {}

    def start_all(self) -> None:
        """Start a bond with every configured node."""
        for name, config in self.configs.items():
            self._start_bond(name, config)

    def _start_bond(self, name: str, config: ManagedNodeConfig) -> None:
        """Construct a bond using the configured topic, ID, and timeout."""
        bond = Bond(
            self.node,
            config.bond_topic,
            config.bond_id,
            on_broken=lambda: self._bond_broken(name, config),
            on_formed=lambda: self._bond_formed(name, config),
        )
        bond.set_heartbeat_timeout(self._duration(config.bond_timeout))
        bond.set_disconnect_timeout(self._duration(config.bond_timeout))
        self._bonds[name] = bond
        bond.start()

    def _bond_formed(self, name: str, config: ManagedNodeConfig) -> None:
        """Update thread-safe status before notifying supervisor policy."""
        with self._lock:
            self._formed[name] = True
            self._broken[name] = False
        if self.on_formed is not None:
            self.on_formed(config)

    def _bond_broken(self, name: str, config: ManagedNodeConfig) -> None:
        """Mark the peer unavailable and notify supervisor policy."""
        with self._lock:
            self._broken[name] = True
            self._formed[name] = False
        if self.on_broken is not None:
            self.on_broken(config)

    def get_status(self, name: str) -> BondStatus:
        """Return the latest status for ``name``; unknown peers are unformed."""
        with self._lock:
            return BondStatus(
                formed=bool(self._formed.get(name, False)),
                broken=bool(self._broken.get(name, False)),
            )

    def all_formed(self) -> bool:
        """Return whether every configured peer currently has a formed bond."""
        with self._lock:
            return bool(self.configs) and all(self._formed.values())

    def stop_all(self) -> None:
        """Shut down every owned bond before the supervisor exits."""
        for bond in tuple(self._bonds.values()):
            bond.shutdown()
        self._bonds.clear()

    @staticmethod
    def _duration(seconds: float) -> Duration:
        """Convert configured seconds to the ROS duration expected by bondpy."""
        return Duration(seconds=seconds)
