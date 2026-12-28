from dataclasses import FrozenInstanceError
from typing import Callable, cast

import pytest

from rclpy.node import Node

from system_alerts.alert import Alert, AlertAction, Event, JsonDict, Level
from system_alerts.listener import AlertListener
from system_alerts.nodes.dashboard.dashboard_app import AlertDashboardServer
from system_alerts.nodes.dashboard.dashboard_state import DashboardState
from system_alerts.publisher import AlertPublisher
from system_alerts.transport import from_ros_message, to_ros_message


class FakeTimer:
    """Minimal timer used to exercise listener scheduling."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def destroy(self) -> None:
        self.cancelled = True


class FakePublisher:
    """In-process publisher that delivers messages to local subscriptions."""

    def __init__(self, node: 'FakeNode') -> None:
        self.node = node
        self.messages: list[object] = []

    def publish(self, message: object) -> None:
        self.messages.append(message)
        for callback in self.node.subscriptions.get('/system_alerts', []):
            callback(message)


class FakeSubscription:
    """Minimal subscription handle used by the fake node."""

    def __init__(self, callback: Callable[[object], None]) -> None:
        self.callback = callback


class FakeNode:
    """Small in-process node implementing the ROS methods used by tests."""

    def __init__(self) -> None:
        self.subscriptions: dict[str, list[Callable[[object], None]]] = {}
        self.publishers: dict[str, FakePublisher] = {}
        self.timers: list[FakeTimer] = []

    def create_publisher(self, msg_type: object, topic: str, qos: object) -> FakePublisher:
        publisher = FakePublisher(self)
        self.publishers[topic] = publisher
        return publisher

    def create_subscription(
        self,
        msg_type: object,
        topic: str,
        callback: Callable[[object], None],
        qos: object,
    ) -> FakeSubscription:
        self.subscriptions.setdefault(topic, []).append(callback)
        return FakeSubscription(callback)

    def destroy_subscription(self, subscription: FakeSubscription) -> None:
        subscription.callback = lambda message: None

    def create_timer(self, period: float, callback: Callable[[], None]) -> FakeTimer:
        timer = FakeTimer(callback)
        self.timers.append(timer)
        return timer

    def destroy_timer(self, timer: FakeTimer) -> bool:
        timer.destroy()
        if timer in self.timers:
            self.timers.remove(timer)
        return True


def test_alert_is_frozen_and_validates_contract() -> None:
    alert = Alert(
        id='motor',
        level=Level.WARN,
        ttl=3.0,
        msg='hot',
        meta={'temp': 80, 'parts': ['motor', 'controller']},
    )

    with pytest.raises(FrozenInstanceError):
        alert.msg = 'cold'  # type: ignore[misc]

    with pytest.raises(ValueError):
        Alert(id='', level=Level.INFO)
    with pytest.raises(ValueError):
        bad_meta = cast(JsonDict, {'bad': object()})
        Alert(id='bad-meta', meta=bad_meta)
    with pytest.raises(ValueError):
        Alert(id='bad-ttl', ttl=-2.0)


def test_publisher_register_raise_update_clear_and_listener_callback() -> None:
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    received: list[tuple[Event, Alert]] = []
    listener = AlertListener(node, lambda event, alert: received.append((event, alert)))
    publisher = AlertPublisher(node)
    alert = Alert(id='motor', level=Level.WARN, ttl=-1.0, msg='hot')

    publisher.register_alert(alert)
    assert publisher.raise_alert('motor') is True
    assert received[0][0] == Event.RAISE

    assert publisher.raise_alert(
        'motor',
        ttl=20.0,
        level=Level.ERR,
        msg='very hot',
    ) is True
    assert received[1][0] == Event.UPDATE
    assert listener.get_alert('motor') == Alert(
        id='motor',
        level=Level.ERR,
        ttl=20.0,
        msg='very hot',
        meta={},
    )

    publisher.clear('motor')
    assert received[-1][0] == Event.CLEAR
    assert listener.get_active_alerts_table() == {}


def test_meta_dictionary_round_trips_through_ros_message() -> None:
    alert = Alert(
        id='metadata',
        meta={'nested': {'count': 2}, 'items': ['a', None, True]},
    )

    action, decoded = from_ros_message(to_ros_message(AlertAction.RAISE, alert))

    assert action == AlertAction.RAISE
    assert decoded.meta == alert.meta


def test_malformed_ros_meta_is_rejected() -> None:
    message = to_ros_message(
        AlertAction.RAISE,
        Alert(id='metadata', meta={'safe': True}),
    )
    message.meta = '[]'

    with pytest.raises(ValueError, match='dictionary'):
        from_ros_message(message)


def test_rate_limit_uses_minimum_time_since_last_published_raise() -> None:
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    publisher = AlertPublisher(node)
    alert = Alert(id='rate', ttl=-1.0)
    publisher.register_alert(alert)

    assert publisher.raise_alert(alert, rate_limit=1.0) is True
    assert publisher.raise_alert(alert, rate_limit=1.0) is False
    assert len(fake_node.publishers['/system_alerts'].messages) == 1


def test_rate_limit_zero_always_publishes() -> None:
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    publisher = AlertPublisher(node)
    alert = Alert(id='instant', ttl=-1.0)

    assert publisher.raise_alert(alert, rate_limit=0.0) is True
    assert publisher.raise_alert(alert, rate_limit=0.0) is True
    assert len(fake_node.publishers['/system_alerts'].messages) == 2


def test_ttl_zero_emits_raise_then_expired() -> None:
    node = cast(Node, FakeNode())
    received: list[tuple[Event, Alert]] = []
    listener = AlertListener(node, lambda event, alert: received.append((event, alert)))
    publisher = AlertPublisher(node)

    publisher.raise_alert(Alert(id='once', ttl=0.0))

    assert [event for event, _ in received] == [Event.RAISE, Event.EXPIRED]
    assert listener.get_active_alerts() == ()


def test_listener_expires_alert_locally() -> None:
    node = cast(Node, FakeNode())
    received: list[tuple[Event, Alert]] = []
    listener = AlertListener(node, lambda event, alert: received.append((event, alert)))
    publisher = AlertPublisher(node)

    publisher.raise_alert(Alert(id='short', ttl=0.01))
    assert listener.is_alert_active('short')
    listener._expire_due()
    assert listener.is_alert_active('short')

    listener._deadlines['short'] = 0.0
    listener._expire_due()
    assert [event for event, _ in received][-1] == Event.EXPIRED
    assert listener.get_alert('short') is None


def test_alert_lookup_is_registered_required_by_id() -> None:
    node = cast(Node, FakeNode())
    publisher = AlertPublisher(node)

    with pytest.raises(KeyError):
        publisher.raise_alert('missing')


def test_ttl_hms_formatting() -> None:
    assert AlertDashboardServer._format_hms(0) == '0:00:00'
    assert AlertDashboardServer._format_hms(59) == '0:00:59'
    assert AlertDashboardServer._format_hms(3661) == '1:01:01'


def test_history_ttl_formatting() -> None:
    assert AlertDashboardServer._format_history_ttl(-1.0) == 'Infinite'
    assert AlertDashboardServer._format_history_ttl(0.0) == '0:00:00'
    assert AlertDashboardServer._format_history_ttl(3661.0) == '1:01:01'


def test_expired_alert_is_raised_again_instead_of_updated() -> None:
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    received: list[tuple[Event, Alert]] = []
    listener = AlertListener(
        node,
        lambda event, alert: received.append((event, alert)),
    )
    publisher = AlertPublisher(node)
    alert = Alert(id='restartable', ttl=0.01)

    publisher.raise_alert(alert)
    listener._deadlines['restartable'] = 0.0
    listener._expire_due()
    publisher.raise_alert(alert)

    assert [event for event, _ in received] == [
        Event.RAISE,
        Event.EXPIRED,
        Event.RAISE,
    ]


def test_infinite_alert_can_be_cleared_without_deadline_entry() -> None:
    """An infinite alert has no deadline dict entry and clear must tolerate it."""
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    received: list[tuple[Event, Alert]] = []
    listener = AlertListener(
        node,
        lambda event, alert: received.append((event, alert)),
    )
    publisher = AlertPublisher(node)
    alert = Alert(id='test-alert', ttl=-1.0)

    publisher.raise_alert(alert)
    publisher.clear(alert)

    assert [event for event, _ in received] == [
        Event.RAISE,
        Event.CLEAR,
    ]
    assert listener.get_alert('test-alert') is None


def test_listener_does_not_reschedule_same_nearest_expiry() -> None:
    """Repeated state reads must keep one timer at the nearest deadline."""
    fake_node = FakeNode()
    node = cast(Node, fake_node)
    listener = AlertListener(node)
    alert = Alert(id='same-deadline', ttl=10.0)

    listener._handle_action(to_ros_message(AlertAction.RAISE, alert))
    timer_count = len(fake_node.timers)

    listener._schedule_next_expiry()
    listener._schedule_next_expiry()

    assert len(fake_node.timers) == timer_count


def test_dashboard_state_tracks_active_and_history() -> None:
    state = DashboardState(history_limit=3)
    alert = Alert(id='motor', level=Level.WARN, ttl=10.0, msg='hot')

    state.handle_event(Event.RAISE, alert)
    assert state.get_active()[0].alert == alert

    updated = Alert(id='motor', level=Level.ERR, ttl=20.0, msg='very hot')
    state.handle_event(Event.UPDATE, updated)
    assert state.get_active()[0].alert == updated

    state.handle_event(Event.CLEAR, updated)
    assert state.get_active() == ()
    assert [entry.event for entry in state.get_history()] == [
        Event.RAISE,
        Event.UPDATE,
        Event.CLEAR,
    ]


def test_dashboard_state_removes_ttl_zero_and_expires() -> None:
    state = DashboardState()
    state.handle_event(Event.RAISE, Alert(id='once', ttl=0.0))
    assert state.get_active() == ()

    alert = Alert(id='short', ttl=1.0)
    state.handle_event(Event.RAISE, alert)
    state.handle_event(Event.EXPIRED, alert)
    assert state.get_active() == ()


def test_dashboard_history_is_bounded() -> None:
    state = DashboardState(history_limit=2)

    for number in range(3):
        state.handle_event(
            Event.RAISE,
            Alert(id=f'alert-{number}', ttl=-1.0),
        )

    history = state.get_history()
    assert len(history) == 2
    assert [entry.alert.id for entry in history] == ['alert-1', 'alert-2']
