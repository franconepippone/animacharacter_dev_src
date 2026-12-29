"""System-level process and lifecycle coordination for the ROS 2 application."""

from __future__ import annotations

import json
import signal
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.guard_condition import GuardCondition

from lifecycle_msgs.msg import State, Transition
from system_alerts import Alert, AlertListener, AlertPublisher, Event, JsonDict, Level
from system_commons import alert_codes as ac

from .bond_manager import BondManager
from .lifecycle_sup_utility import LifecycleNodeSupervisor
from .node_config import ManagedNodeConfig, NodeType, parse_node_config
from .ros_async_utils import BetterAsyncNode, run_parallel, wait_until


SHUTDOWN_TRIGGER_ALERTS: frozenset[str] = frozenset(
    {
        ac.CORE_BOND_LOST,
        ac.CORE_PROCESS_CRASH,
        ac.HARDWARE_CONTROLLER_FATAL,
    }
)


@dataclass(slots=True)
class ShutdownState:
    """One-shot shutdown latch shared by signals, alerts, and bond callbacks."""

    initiated: bool = False
    pending: bool = False
    reason: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class Supervisor(BetterAsyncNode):
    """Owns system-wide startup, health monitoring, and graceful shutdown.

    The supervisor is the coordination layer between launch-managed processes
    and lifecycle nodes. Bonds report peer availability; lifecycle services
    perform ordered activation/teardown; system alerts communicate persistent
    faults without making logs the system's state channel.
    """

    def __init__(self) -> None:
        """Load the node table and create the ROS resources used for supervision."""
        super().__init__("supervisor")

        self.reentrant_group = ReentrantCallbackGroup()
        self.shutdown_state = ShutdownState()

        # Launch resolves the package share, reads the YAML, and passes its
        # validated node table as a ROS parameter.
        self.declare_parameter("managed_nodes_json", "")
        managed_nodes_json = self.get_parameter("managed_nodes_json").value
        if not isinstance(managed_nodes_json, str) or not managed_nodes_json:
            raise ValueError("Launch must provide the 'managed_nodes_json' parameter")
        self.node_configs = parse_node_config(json.loads(managed_nodes_json))
        self.lifecycle_sups = {
            name: LifecycleNodeSupervisor(self, config.ros_name)
            for name, config in self.node_configs.items()
            if config.lifecyclable
        }

        self.alert_publisher = AlertPublisher(self)
        self.alert_listener = AlertListener(self, self.on_system_alert)

        # The guard wakes the executor immediately instead of polling a flag.
        self.shutdown_guard: GuardCondition = self.create_guard_condition(
            self.on_shutdown_guard_triggered,
            callback_group=self.reentrant_group,
        )
        self.bonds = BondManager(
            self,
            self.node_configs,
            on_formed=self.on_bond_formed,
            on_broken=self.on_bond_broken,
        )

        self.create_one_shot_timer(
            0.0,
            self.entrypoint,
            callback_group=self.reentrant_group,
        )
        self.get_logger().info("Supervisor node instantiated.")

    def on_system_alert(self, event: Event, alert: Alert) -> None:
        """Start teardown only for fatal alerts listed in the shutdown policy."""
        if event not in (Event.RAISE, Event.UPDATE):
            return
        if alert.level != Level.FATAL or alert.id not in SHUTDOWN_TRIGGER_ALERTS:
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
        """Record a recovered peer and clear its non-core connectivity warning."""
        self.get_logger().info(f"Bond formed for {config.node_name}: {config.bond_id}")
        if config.type == NodeType.NON_CORE:
            self.alert_publisher.clear(ac.NONCORE_BOND_LOST)

    def on_bond_broken(self, config: ManagedNodeConfig) -> None:
        """Escalate core loss to shutdown and retain warnings for non-core loss."""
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
        meta: JsonDict | None = None,
    ) -> None:
        """Latch one request, publish its alert, and wake the ROS executor."""
        if not self._accept_shutdown_request(reason, level, meta):
            return
        self.shutdown_guard.trigger()

    def _accept_shutdown_request(
        self,
        reason: str,
        level: Level,
        meta: JsonDict | None,
    ) -> bool:
        """Record and publish the first shutdown cause; return if newly accepted."""
        with self.shutdown_state.lock:
            if self.shutdown_state.initiated:
                return False
            self.shutdown_state.initiated = True
            self.shutdown_state.pending = True
            self.shutdown_state.reason = reason

        alert_meta: JsonDict = {"reason": reason}
        alert_meta.update(meta or {})
        self.alert_publisher.raise_alert(
            Alert(
                id=ac.SUPERVISOR_SHUTDOWN,
                level=level,
                ttl=-1.0,
                msg=f"Graceful shutdown initiated: {reason}",
                meta=alert_meta,
            )
        )
        self.get_logger().warning(f"Graceful shutdown requested: {reason}")
        return True

    def on_shutdown_guard_triggered(self) -> None:
        """Schedule graceful teardown or convert a signal wakeup into a request.

        SIGINT triggers the guard directly because Python signal handlers must
        not make ROS service calls or publish alerts. Normal requests set the
        pending flag before triggering this callback.
        """
        with self.shutdown_state.lock:
            should_accept_signal = not self.shutdown_state.initiated
            should_start_shutdown = self.shutdown_state.pending
            if should_start_shutdown:
                self.shutdown_state.pending = False

        if should_accept_signal:
            self._accept_shutdown_request("SIGINT received", Level.WARN, None)
            with self.shutdown_state.lock:
                self.shutdown_state.pending = False
            should_start_shutdown = True

        if should_start_shutdown:
            self.create_async_task(self.shutdown_system())

    async def entrypoint(self) -> None:
        """Run startup after the executor is active and shut down on core failure."""
        self.get_logger().info("Supervisor startup procedure entered.")
        ok = await self.startup_system()
        if not ok:
            self.request_graceful_shutdown(
                "startup bond or lifecycle validation failed",
                Level.FATAL,
            )
            return
        self.get_logger().info("Supervisor startup procedure completed.")

    async def startup_system(self) -> bool:
        """Wait for bonds, then transition every configured lifecycle node active.

        Core failures abort startup. Non-core connectivity or activation
        failures raise persistent warnings and do not block other nodes.
        """
        self.bonds.start_all()

        bond_operations: list[Callable[[], Awaitable[bool]]] = []
        bond_timeouts: list[float] = []
        for name, config in self.node_configs.items():
            bond_operations.append(
                lambda name=name, config=config: wait_until(
                    self,
                    lambda name=name: self.bonds.get_status(name).formed,
                    config.bond_timeout,
                    poll_interval=0.05,
                )
            )
            bond_timeouts.append(config.bond_timeout)

        # Start each bond wait together; a slow peer must not extend another's limit.
        bond_results = await run_parallel(self, bond_operations, bond_timeouts)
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

        # Lifecycle service requests are also concurrent, with a timeout per node.
        lifecycle_operations: list[Callable[[], Awaitable[bool]]] = []
        lifecycle_timeouts: list[float] = []
        for name, config in self.node_configs.items():
            if not config.lifecyclable:
                continue
            sup = self.lifecycle_sups[name]
            lifecycle_operations.append(
                lambda sup=sup, config=config: self.lifecycle_to_active(
                    sup,
                    config,
                )
            )
            lifecycle_timeouts.append(config.lifecycle_timeout)

        lifecycle_results = await run_parallel(
            self,
            lifecycle_operations,
            lifecycle_timeouts,
        )
        for (_, config), result in zip(
            (
                (name, config)
                for name, config in self.node_configs.items()
                if config.lifecyclable
            ),
            lifecycle_results,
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
        """Configure an unconfigured node and request its ACTIVE state."""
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

    async def shutdown_system(self) -> None:
        """Request lifecycle shutdown concurrently, then stop ROS and bonds."""
        if not self.shutdown_state.initiated:
            return
        self.get_logger().warning(
            f"System graceful shutdown initiated: {self.shutdown_state.reason}"
        )

        operations: list[Callable[[], Awaitable[bool]]] = []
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

        shutdown_results = await run_parallel(
            self,
            operations,
            [config.shutdown_timeout for config in configs],
        )
        for config, result in zip(configs, shutdown_results):
            if result is not True:
                self.get_logger().warning(
                    f"Lifecycle shutdown timed out or failed for {config.node_name}"
                )

        # Launch watches this process; exiting rclpy triggers the process teardown.
        self.bonds.stop_all()
        self.alert_listener.destroy()
        self.get_logger().warning("Destroying rclpy context after graceful shutdown.")
        rclpy.shutdown(context=self.context)


def _on_sigint(node: Supervisor) -> None:
    """Wake the executor so its guard callback can process SIGINT safely."""
    node.shutdown_guard.trigger()


def main(args: list[str] | None = None) -> None:
    """Initialize the ROS process and keep the supervisor executor spinning."""
    rclpy.init(args=args)
    node = Supervisor()
    previous_sigint = signal.signal(
        signal.SIGINT,
        lambda *_signal_args: _on_sigint(node),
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
