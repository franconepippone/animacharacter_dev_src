from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Callable

from bondpy.bondpy import Bond
from rclpy.node import Node

from .node_config import ManagedNodeConfig


@dataclass(frozen=True, slots=True)
class BondStatus:
    formed: bool
    broken: bool


class BondManager:
    """Create and track one bondpy Bond for every configured managed node."""

    def __init__(
        self,
        node: Node,
        configs: dict[str, ManagedNodeConfig],
        on_formed: Callable[[ManagedNodeConfig], None] | None = None,
        on_broken: Callable[[ManagedNodeConfig], None] | None = None,
    ) -> None:
        self.node = node
        self.configs = configs
        self.on_formed = on_formed
        self.on_broken = on_broken
        self._lock = Lock()
        self._formed: dict[str, bool] = {name: False for name in configs}
        self._broken: dict[str, bool] = {name: False for name in configs}
        self._bonds: dict[str, Bond] = {}

    def start_all(self) -> None:
        for name, config in self.configs.items():
            self._start_bond(name, config)

    def _start_bond(self, name: str, config: ManagedNodeConfig) -> None:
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
        with self._lock:
            self._formed[name] = True
            self._broken[name] = False
        if self.on_formed is not None:
            self.on_formed(config)

    def _bond_broken(self, name: str, config: ManagedNodeConfig) -> None:
        with self._lock:
            self._broken[name] = True
            self._formed[name] = False
        if self.on_broken is not None:
            self.on_broken(config)

    def get_status(self, name: str) -> BondStatus:
        with self._lock:
            return BondStatus(
                formed=bool(self._formed.get(name, False)),
                broken=bool(self._broken.get(name, False)),
            )

    def all_formed(self) -> bool:
        with self._lock:
            return bool(self.configs) and all(self._formed.values())

    def stop_all(self) -> None:
        for bond in tuple(self._bonds.values()):
            bond.shutdown()
        self._bonds.clear()

    @staticmethod
    def _duration(seconds: float) -> object:
        from rclpy.duration import Duration

        return Duration(seconds=seconds)
