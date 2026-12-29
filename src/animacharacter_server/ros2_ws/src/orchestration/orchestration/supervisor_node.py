from __future__ import annotations

import signal
import threading
from pathlib import Path
from typing import Callable

import rclpy
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup, ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor

from lifecycle_msgs.msg import State, Transition
from system_alerts import Alert, AlertListener, AlertPublisher, Event, Level
from system_commons import alert_codes as ac

from ament_index_python.packages import get_package_share_directory

from .bond_manager import BondManager
from .lifecycle_sup_utility import LifecycleNodeSupervisor
from .node_config import ManagedNodeConfig, NodeType, load_node_config
from .ros_async_utils import BetterAsyncNode, wait_until


class Supervisor(BetterAsyncNode):
    """Coordinates bond formation, lifecycle activation, and graceful teardown."""

    def __init__(self) -> None:
        super().__init__("supervisor")

        self.reentrant_group = ReentrantCallbackGroup()
        self.shutdown_group = MutuallyExclusiveCallbackGroup()
        self.shutdown_lock = threading.Lock()
        self.shutdown_started = False
        self.shutdown_reason = ""
        self.shutdown_level = Level.WARN
        self._shutdown_requested = False

        package_share = Path(get_package_share_directory("orchestration"))
        config_path = package_share / "config" / "nodes.yaml"
        self.node_configs = load_node_config(config_path)
        self.lifecycle_sups = {
            name: LifecycleNodeSupervisor(self, config.ros_name)
            for name, config in self.node_configs.items()
            if config.lifecyclable
        }

        self.alert_publisher = AlertPublisher(self)
        self.alert_listener = AlertListener(self, self.on_system_alert)

        self.bonds = BondManager(
            self,
            self.node_configs,
            on_formed=self.on_bond_formed,
            on_broken=self.on_bond_broken,
        )

        self.create_timer(
            0.1,
            self.poll_shutdown_request,
            callback_group=self.reentrant_group,
        )
        self.create_one_shot_timer(
            0.0,
            self.entrypoint,
            callback_group=self.reentrant_group,
        )
        self.get_logger().info("Supervisor node instantiated.")

    def on_system_alert(self, event: Event, alert: Alert) -> None:
        if event not in (Event.RAISE, Event.UPDATE):
            return
        if alert.level != Level.FATAL:
            return
        self.get_logger().fatal(
            f"Fatal system alert received: id={alert.id}, message={alert.msg}"
        )
        self.request_graceful_shutdown(
            f"fatal system alert {alert.id}",
            Level.FATAL,
            alert.meta,
        )

    def on_bond_formed(self, config: ManagedNodeConfig) -> None:
        self.get_logger().info(f"Bond formed for {config.node_name}: {config.bond_id}")
        if config.type == NodeType.NON_CORE:
            self.alert_publisher.clear(ac.NONCORE_BOND_LOST)

    def on_bond_broken(self, config: ManagedNodeConfig) -> None:
        if config.type == NodeType.CORE:
            self.get_logger().error(
                f"Core bond broken: {config.node_name} ({config.bond_id})"
            )
            self.alert_publisher.raise_alert(
                Alert(
                    id=ac.CORE_BOND_LOST,
                    level=Level.FATAL,
                    ttl=-1.0,
                    msg=f"Core node bond lost: {config.node_name}",
                    meta={"node_name": config.node_name, "bond_id": config.bond_id},
                )
            )
            self.request_graceful_shutdown(
                f"core bond lost: {config.node_name}",
                Level.FATAL,
            )
            return

        self.get_logger().warning(
            f"Non-core bond broken: {config.node_name} ({config.bond_id})"
        )
        self.alert_publisher.raise_alert(
            Alert(
                id=ac.NONCORE_BOND_LOST,
                level=Level.WARN,
                ttl=-1.0,
                msg=f"Non-core node bond lost: {config.node_name}",
                meta={"node_name": config.node_name, "bond_id": config.bond_id},
            )
        )

    def request_graceful_shutdown(
        self,
        reason: str,
        level: Level = Level.WARN,
        meta: dict[str, object] | None = None,
    ) -> None:
        with self.shutdown_lock:
            if self.shutdown_started or self._shutdown_requested:
                return
            self.shutdown_started = True
            self._shutdown_requested = True
            self.shutdown_reason = reason
            self.shutdown_level = level

        self.alert_publisher.raise_alert(
            Alert(
                id=ac.SUPERVISOR_SHUTDOWN,
                level=level,
                ttl=-1.0,
                msg=f"Graceful shutdown initiated: {reason}",
                meta={"reason": reason, **(meta or {})},
            )
        )
        self.get_logger().warning(f"Graceful shutdown requested: {reason}")

    def poll_shutdown_request(self) -> None:
        if not self._shutdown_requested:
            return
        if self.executor is None:
            return
        self._shutdown_requested = False
        self.executor.create_task(self.shutdown_system())

    async def entrypoint(self) -> None:
        self.get_logger().info("Supervisor startup procedure entered.")
        ok = await self.spinup_system()
        if not ok:
            self.request_graceful_shutdown(
                "startup bond or lifecycle validation failed",
                Level.FATAL,
            )
            return
        self.get_logger().info("Supervisor startup procedure completed.")

    async def spinup_system(self) -> bool:
        self.bonds.start_all()

        bond_operations: list[Callable[[], object]] = []
        for name, config in self.node_configs.items():
            bond_operations.append(
                lambda name=name, config=config: wait_until(
                    self,
                    lambda name=name: self.bonds.get_status(name).formed,
                    config.bond_timeout,
                    poll_interval=0.05,
                )
            )
        bond_results = await self.run_parallel(bond_operations)
        for (name, config), deadline_ok in zip(
            self.node_configs.items(),
            bond_results,
        ):
            if deadline_ok:
                continue
            if config.type == NodeType.CORE:
                self.get_logger().error(
                    f"Core bond timeout for {config.node_name} "
                    f"after {config.bond_timeout:.1f}s"
                )
                return False
            self.get_logger().warning(
                f"Non-core bond timeout for {config.node_name}; "
                "continuing in background."
            )
            self.alert_publisher.raise_alert(
                Alert(
                    id=ac.NONCORE_BOND_LOST,
                    level=Level.WARN,
                    ttl=-1.0,
                    msg=f"Non-core node bond unavailable: {config.node_name}",
                    meta={"node_name": config.node_name, "bond_id": config.bond_id},
                )
            )

        operations: list[Callable[[], object]] = []
        for name, config in self.node_configs.items():
            if not config.lifecyclable:
                continue
            sup = self.lifecycle_sups[name]
            operations.append(
                lambda sup=sup, config=config: self.lifecycle_to_active(
                    sup,
                    config,
                )
            )

        results = await self.run_parallel(operations)
        for (name, config), result in zip(
            (
                (name, config)
                for name, config in self.node_configs.items()
                if config.lifecyclable
            ),
            results,
        ):
            if result is True:
                continue
            if config.type == NodeType.CORE:
                self.get_logger().error(
                    f"Core node {config.node_name} failed to reach active"
                )
                return False
            self.get_logger().warning(
                f"Non-core node {config.node_name} failed to reach active"
            )
            self.alert_publisher.raise_alert(
                Alert(
                    id=ac.NODE_LIFECYCLE_FAILED,
                    level=Level.WARN,
                    ttl=-1.0,
                    msg=f"Lifecycle failed: {config.node_name}",
                    meta={"node_name": config.node_name},
                )
            )
        return True

    async def lifecycle_to_active(
        self,
        sup: LifecycleNodeSupervisor,
        config: ManagedNodeConfig,
    ) -> bool:
        state = await sup.get_state_async(config.lifecycle_timeout)
        if state is None:
            return False
        if state == State.PRIMARY_STATE_ACTIVE:
            return True
        if state == State.PRIMARY_STATE_UNCONFIGURED:
            configured = await sup.change_state_async(
                Transition.TRANSITION_CONFIGURE,
                config.lifecycle_timeout,
            )
            if not configured.success:
                return False
        inactive = await sup.change_state_async(
            Transition.TRANSITION_ACTIVATE,
            config.lifecycle_timeout,
        )
        return bool(inactive.success)

    async def run_parallel(
        self,
        operations: list[Callable[[], object]],
    ) -> tuple[object | None, ...]:
        executor = self.executor
        if executor is None:
            raise RuntimeError("Supervisor executor is unavailable")
        tasks = [executor.create_task(operation()) for operation in operations]
        timeout = max(
            (
                config.lifecycle_timeout
                for config in self.node_configs.values()
                if config.lifecyclable
            ),
            default=10.0,
        )
        results: list[object | None] = []
        for task in tasks:
            result = await self.wait_future(task, timeout)
            results.append(result)
        return tuple(results)

    async def shutdown_system(self) -> None:
        if not self.shutdown_started:
            return
        self.get_logger().warning(
            f"System graceful shutdown initiated: {self.shutdown_reason}"
        )

        operations: list[Callable[[], object]] = []
        configs: list[ManagedNodeConfig] = []
        for name, config in self.node_configs.items():
            if not config.lifecyclable:
                continue
            sup = self.lifecycle_sups[name]
            configs.append(config)
            operations.append(
                lambda sup=sup, config=config: sup.shutdown_async(
                    config.shutdown_timeout
                )
            )

        executor = self.executor
        if executor is not None:
            tasks = [executor.create_task(operation()) for operation in operations]
            for config, task in zip(configs, tasks):
                result = await self.wait_future(task, config.shutdown_timeout)
                if result is not True:
                    self.get_logger().warning(
                        f"Lifecycle shutdown timed out or failed for "
                        f"{config.node_name}"
                    )

        self.bonds.stop_all()
        self.alert_listener.destroy()
        self.get_logger().warning("Destroying rclpy context after graceful shutdown.")
        rclpy.shutdown(context=self.context)


def _on_sigint(node: Supervisor) -> None:
    node.request_graceful_shutdown("SIGINT received", Level.WARN)


def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = Supervisor()
    previous_sigint = signal.signal(
        signal.SIGINT,
        lambda _signum, _frame: _on_sigint(node),
    )

    executor = MultiThreadedExecutor()
    executor.add_node(node)
    try:
        executor.spin()
    finally:
        signal.signal(signal.SIGINT, previous_sigint)
        if rclpy.ok(context=node.context):
            node.bonds.stop_all()
            node.alert_listener.destroy()
            node.destroy_node()
        rclpy.shutdown(context=node.context)
