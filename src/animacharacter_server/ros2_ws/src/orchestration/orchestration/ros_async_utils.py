"""Executor-aware async building blocks used by orchestration workflows."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar, cast

from rclpy.callback_groups import CallbackGroup, ReentrantCallbackGroup
from rclpy.executors import Executor
from rclpy.node import Node
from rclpy.task import Future, Task
from rclpy.timer import Timer

T = TypeVar("T")

_DEFAULT_CALLBACK_GROUP = ReentrantCallbackGroup()


def _schedule(executor: Executor, awaitable: Awaitable[T]) -> Task[T]:
    """Schedule an awaitable despite rclpy's callback-only executor annotation."""
    callback = cast(Callable[[], T], awaitable)
    return cast(Task[T], executor.create_task(callback))


async def asleep(node: Node, seconds: float) -> None:
    """Wait for a timer interval without blocking an executor worker."""
    future: Future[None] = Future()

    def wakeup() -> None:
        if not future.done():
            future.set_result(None)

    timer = node.create_timer(seconds, wakeup, callback_group=_DEFAULT_CALLBACK_GROUP)
    try:
        await future
    finally:
        node.destroy_timer(timer)


async def agather(
    node: Node,
    *coroutines: Awaitable[T],
    executor: Executor | None = None,
) -> tuple[T, ...]:
    """Schedule related coroutines concurrently and return results in input order.

    The supervisor uses this to transition multiple managed nodes without
    serializing their lifecycle service requests.
    """
    if executor is None:
        executor = node.executor
    if executor is None:
        raise RuntimeError("No executor provided and node has no executor.")

    tasks = [_schedule(executor, coro) for coro in coroutines]
    # These tasks are the original coroutines, not timeout wrappers; all finish
    # with their declared T result unless they raise.
    return cast(tuple[T, ...], tuple([await task for task in tasks]))


def create_one_shot_timer(
    node: Node,
    delay: float,
    callback: Callable[[], Awaitable[Any]],
    callback_group: CallbackGroup | None = None,
) -> Timer:
    """Schedule an async callback once using the node's executor.

    The supervisor uses this to begin startup only after executor spinning
    starts, rather than doing ROS work during node construction.
    """
    timer: Timer

    async def wrapped_callback() -> None:
        node.destroy_timer(timer)
        await callback()

    callback_for_timer = cast(Callable[..., Any], wrapped_callback)
    timer = node.create_timer(
        delay,
        callback_for_timer,
        callback_group or _DEFAULT_CALLBACK_GROUP,
    )
    return timer


async def wait_future(
    node: Node,
    future: Future[T],
    timeout: float,
    callback_group: CallbackGroup | None = None,
) -> T | None:
    """Await a ROS future without blocking the executor thread.

    Return ``None`` if the timeout fires first. The original future is not
    cancelled, because a late response may still be useful to its ROS client.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    result_future: Future[T | None] = Future()

    def complete(source: Future[T]) -> None:
        if result_future.done():
            return
        exception = source.exception()
        if exception is not None:
            result_future.set_exception(exception)
        else:
            result_future.set_result(source.result())

    def on_timeout() -> None:
        if not result_future.done():
            result_future.set_result(None)

    future.add_done_callback(complete)
    timer = node.create_timer(
        timeout,
        on_timeout,
        callback_group=callback_group or _DEFAULT_CALLBACK_GROUP,
    )
    try:
        return await result_future
    finally:
        node.destroy_timer(timer)


async def wait_until(
    node: Node,
    predicate: Callable[[], bool],
    timeout: float,
    poll_interval: float = 0.05,
) -> bool:
    """Poll a status predicate using ROS timers rather than blocking sleeps.

    Bond formation is asynchronous, so the supervisor uses this helper to wait
    for bond callbacks while the executor continues processing ROS messages.
    """
    if timeout < 0:
        raise ValueError("timeout must not be negative")
    if poll_interval <= 0:
        raise ValueError("poll_interval must be positive")

    elapsed = 0.0
    while elapsed < timeout:
        if predicate():
            return True
        interval = min(poll_interval, timeout - elapsed)
        await asleep(node, interval)
        elapsed += interval
    return predicate()


async def run_parallel(
    node: Node,
    operations: Sequence[Callable[[], Awaitable[T]]],
    timeout: float | Sequence[float],
) -> tuple[T | None, ...]:
    """Run operations concurrently with a timeout limit for each operation.

    ``timeout`` may be shared by all operations or contain one duration per
    operation. All timeout waiters start together, so result ordering does not
    lengthen a later operation's timeout. Results preserve input order; an
    operation that times out yields ``None`` and is not cancelled.
    """
    if not operations:
        return ()

    if isinstance(timeout, (int, float)):
        timeouts = [float(timeout)] * len(operations)
    else:
        timeouts = [float(value) for value in timeout]
        if len(timeouts) != len(operations):
            raise ValueError("timeout count must match operation count")
    if any(value <= 0 for value in timeouts):
        raise ValueError("timeouts must be positive")

    executor = node.executor
    if executor is None:
        raise RuntimeError("No executor provided.")

    operation_futures = [
        _schedule(executor, operation())
        for operation in operations
    ]
    waiters = [
        _schedule(executor, wait_future(node, future, limit))
        for future, limit in zip(operation_futures, timeouts)
    ]
    return tuple([await waiter for waiter in waiters])


class BetterAsyncNode(Node):
    """ROS node with executor-aware helpers for async supervisor workflows.

    These methods keep timers and concurrent service operations attached to
    the node that owns the corresponding ROS clients and publishers.
    """

    async def asleep(self, seconds: float) -> None:
        """Wait for a timer interval without blocking the executor."""
        await asleep(self, seconds)

    def create_async_task(
        self,
        awaitable: Awaitable[T],
        executor: Executor | None = None,
    ) -> Future[T]:
        """Schedule one awaitable on this node's executor."""
        selected_executor = executor or self.executor
        if selected_executor is None:
            raise RuntimeError("No executor provided and node has no executor.")
        return _schedule(selected_executor, awaitable)

    async def agather(
        self,
        *coroutines: Awaitable[T],
        executor: Executor | None = None,
    ) -> tuple[T, ...]:
        """Schedule and await several coroutines concurrently."""
        return await agather(self, *coroutines, executor=executor)

    def create_one_shot_timer(
        self,
        delay: float,
        callback: Callable[[], Awaitable[Any]],
        callback_group: CallbackGroup | None = None,
    ) -> Timer:
        """Schedule an async callback for one execution after ``delay``."""
        return create_one_shot_timer(self, delay, callback, callback_group)

    async def wait_future(
        self,
        future: Future[T],
        timeout: float,
        callback_group: CallbackGroup | None = None,
    ) -> T | None:
        """Await a ROS future, returning ``None`` if its timeout expires."""
        return await wait_future(self, future, timeout, callback_group)

    async def wait_until(
        self,
        predicate: Callable[[], bool],
        timeout: float,
        poll_interval: float = 0.05,
    ) -> bool:
        """Wait asynchronously until a status predicate succeeds or times out."""
        return await wait_until(self, predicate, timeout, poll_interval)

    async def run_parallel(
        self,
        operations: Sequence[Callable[[], Awaitable[T]]],
        timeout: float | Sequence[float],
    ) -> tuple[T | None, ...]:
        """Run executor-managed operations concurrently with timeout limits."""
        return await run_parallel(self, operations, timeout)
