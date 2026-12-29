"""Remote lifecycle service client used by the system supervisor."""

from typing import cast

from lifecycle_msgs.msg import Transition, State
from lifecycle_msgs.srv import ChangeState, GetState
from rclpy.node import Node
from rclpy.callback_groups import ReentrantCallbackGroup

from orchestration.ros_async_utils import wait_future

def _make_failed_response() -> ChangeState.Response:
    """Build the standard negative response used for unavailable services."""
    response = ChangeState.Response()
    response.success = False
    return response


class LifecycleNodeSupervisor:
    """Async/sync client for a remote ROS lifecycle node.

    The system supervisor owns one instance per lifecyclable process. It wraps
    the standard lifecycle services so startup and teardown can be coordinated
    concurrently without embedding service details in supervisor policy.
    """

    def __init__(self, host_node: Node, target_node_name: str) -> None:
        """Create lifecycle service clients under the host node's executor."""
        self.host_node: Node = host_node
        self.target_node_name: str = target_node_name
        self.logger = host_node.get_logger().get_child(
            f'lfcyclesup__{target_node_name.lstrip("/")}'
        )

        group = ReentrantCallbackGroup()
        self._change_state_client = host_node.create_client(
            ChangeState, f"{self.target_node_name}/change_state",
            callback_group=group
        )
        self._get_state_client = host_node.create_client(
            GetState, f"{self.target_node_name}/get_state",
            callback_group=group
        )

    def wait_readyness(self, timeout_each: float) -> None:
        """Block until both services appear; intended for non-callback setup."""
        self._change_state_client.wait_for_service(timeout_sec=timeout_each)
        self._get_state_client.wait_for_service(timeout_sec=timeout_each)

    def is_ready(self) -> bool:
        """Return whether both services needed for state transitions are ready."""
        return (
            self._change_state_client.service_is_ready()
            and self._get_state_client.service_is_ready()
        )

    # standardize both async and sync api

    def get_state(self, timeout: float = 1000) -> int | None:
        """Read the remote node's lifecycle state using a synchronous call."""
        return self._call_get_state_sync(timeout)

    def change_state(self, transition_id: int, timeout: float = 1000) -> ChangeState.Response:
        """Request a transition synchronously and return its service response."""
        return self._call_change_state_sync(transition_id, timeout)

    async def get_state_async(self, timeout: float = 1000) -> int | None:
        """Read the remote lifecycle state without blocking the executor."""
        return await self._call_get_state_async(timeout)

    async def change_state_async(
        self,
        transition_id: int,
        timeout: float = 1000,
    ) -> ChangeState.Response:
        """Request a transition asynchronously and return its service response."""
        return await self._call_change_state_async(transition_id, timeout)

    def configure(self, timeout: float = 1000) -> bool:
        """Request the CONFIGURE transition with a blocking service call."""
        resp = self.change_state(Transition.TRANSITION_CONFIGURE, timeout)
        return bool(resp.success)

    async def configure_async(self, timeout: float = 1000) -> bool:
        """Request the CONFIGURE transition without blocking the executor."""
        resp = await self.change_state_async(Transition.TRANSITION_CONFIGURE, timeout)
        return bool(resp.success)

    def activate(self, timeout: float = 1000) -> bool:
        """Request the ACTIVATE transition with a blocking service call."""
        resp = self.change_state(Transition.TRANSITION_ACTIVATE, timeout)
        return bool(resp.success)

    async def activate_async(self, timeout: float = 1000) -> bool:
        """Request the ACTIVATE transition without blocking the executor."""
        resp = await self.change_state_async(Transition.TRANSITION_ACTIVATE, timeout)
        return bool(resp.success)
    
    def cleanup(self, timeout: float = 1000) -> bool:
        """Request the CLEANUP transition with a blocking service call."""
        resp = self.change_state(Transition.TRANSITION_CLEANUP, timeout)
        return bool(resp.success)

    async def cleanup_async(self, timeout: float = 1000) -> bool:
        """Request the CLEANUP transition without blocking the executor."""
        resp = await self.change_state_async(Transition.TRANSITION_CLEANUP, timeout)
        return bool(resp.success)

    async def transition_async(self, transition_id: int, timeout: float = 1000) -> bool:
        """Request a transition by ID for caller-defined lifecycle workflows."""
        response = await self.change_state_async(transition_id, timeout)
        return bool(response.success)
    
    def shutdown(self, timeout_each: float = 1000) -> bool:
        """Select the valid SHUTDOWN transition and request it synchronously.

        ``timeout_each`` applies separately to reading state and changing it,
        so the worst-case elapsed time is about twice that value.
        """
        state = self.get_state(timeout_each)

        if state is None:
            return False

        if state == State.PRIMARY_STATE_UNCONFIGURED:
            transition = Transition.TRANSITION_UNCONFIGURED_SHUTDOWN
        elif state == State.PRIMARY_STATE_INACTIVE:
            transition = Transition.TRANSITION_INACTIVE_SHUTDOWN
        elif state == State.PRIMARY_STATE_ACTIVE:
            transition = Transition.TRANSITION_ACTIVE_SHUTDOWN
        else:
            self.logger.warning(
                f"Cannot shutdown from lifecycle state {state}"
            )
            return False
        
        resp = self.change_state(transition, timeout_each)
        return bool(resp.success)

    async def shutdown_async(self, timeout_each: float = 1000) -> bool:
        """Select and request the valid SHUTDOWN transition asynchronously.

        ``timeout_each`` applies separately to reading state and changing it,
        so the worst-case elapsed time is about twice that value.
        """
        state = await self.get_state_async(timeout_each)

        if state is None:
            return False

        if state == State.PRIMARY_STATE_UNCONFIGURED:
            transition = Transition.TRANSITION_UNCONFIGURED_SHUTDOWN
        elif state == State.PRIMARY_STATE_INACTIVE:
            transition = Transition.TRANSITION_INACTIVE_SHUTDOWN
        elif state == State.PRIMARY_STATE_ACTIVE:
            transition = Transition.TRANSITION_ACTIVE_SHUTDOWN
        else:
            self.logger.warning(
                f"Cannot shutdown from lifecycle state {state}"
            )
            return False
        
        resp = await self.change_state_async(transition, timeout_each)
        return bool(resp.success)

    # --- internal helpers ---
    def _call_get_state_sync(self, timeout: float = 1000) -> int | None:
        """Call ``get_state`` synchronously, returning ``None`` on timeout."""
        if not self._get_state_client.service_is_ready():
            self.logger.warning(f"get_state service not ready yet for {self.target_node_name}")
            return None

        request = GetState.Request()
        resp = cast(
            GetState.Response | None,
            self._get_state_client.call(request, timeout),
        )
        if resp is None:
            self.logger.debug(f"get_state call returned no response for {self.target_node_name}")
            return None

        return resp.current_state.id

    async def _call_get_state_async(self, timeout: float = 1000) -> int | None:
        """Call ``get_state`` asynchronously, returning ``None`` on timeout."""
        if not self._get_state_client.service_is_ready():
            self.logger.warning(f"get_state service not ready yet for {self.target_node_name}")
            return None

        request = GetState.Request()
        resp = cast(
            GetState.Response | None,
            await wait_future(self.host_node, self._get_state_client.call_async(request), timeout)
        )

        if resp is None:
            self.logger.debug(f"get_state call returned no response for {self.target_node_name}")
            return None

        return resp.current_state.id

    def _call_change_state_sync(
        self,
        transition_id: int,
        timeout: float = 1000,
    ) -> ChangeState.Response:
        """Call ``change_state`` synchronously and normalize unavailable results."""
        if not self._change_state_client.service_is_ready():
            self.logger.warning(f"change_state service not ready yet for {self.target_node_name}")
            return _make_failed_response()

        request = ChangeState.Request()
        request.transition.id = transition_id

        resp = cast(
            ChangeState.Response | None,
            self._change_state_client.call(request, timeout),
        )
        if resp is None:
            self.logger.debug(f"change_state call returned no response for {self.target_node_name}")
            return _make_failed_response()

        return resp

    async def _call_change_state_async(
        self,
        transition_id: int,
        timeout: float = 1000,
    ) -> ChangeState.Response:
        """Call ``change_state`` asynchronously and normalize timeout results."""
        if not self._change_state_client.service_is_ready():
            self.logger.warning(f"change_state service not ready yet for {self.target_node_name}")
            return _make_failed_response()

        request = ChangeState.Request()
        request.transition.id = transition_id

        resp = cast(
            ChangeState.Response | None,
            await wait_future(self.host_node, self._change_state_client.call_async(request), timeout)
        )

        if resp is None:
            self.logger.debug(f"change_state call returned no response for {self.target_node_name}")
            return _make_failed_response()

        return resp