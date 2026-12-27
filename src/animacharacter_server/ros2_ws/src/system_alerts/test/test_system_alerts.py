from dataclasses import FrozenInstanceError
from typing import Callable, cast

import pytest

from rclpy.node import Node

from system_alerts.alert import Alert, AlertAction, Event, Level
from system_alerts.listener import AlertListener
from system_alerts.publisher import AlertPublisher
from system_alerts.transport import from_ros_message, to_ros_message


class FakeTimer:
    """Minimal timer used to exercise listener scheduling."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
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
        Alert(id='bad-meta', meta={'bad': object()})  # type: ignore[reportArgumentType]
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
