"""Tests for the threaded TCP alert broadcaster."""

from __future__ import annotations

import json
import socket
import time

from system_alerts.alert import Alert, Event, Level
from system_alerts.nodes.alert_broadcaster.broadcaster_node import (
    encode_alert_event,
)
from system_alerts.nodes.alert_broadcaster.broadcasters import (
    TcpAlertBroadcaster,
)


def _wait_for_client_count(
    broadcaster: TcpAlertBroadcaster,
    expected: int,
    timeout: float = 2.0,
) -> None:
    """Wait until the TCP server has registered every test client."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if broadcaster.client_count() == expected:
            return
        time.sleep(0.01)
    raise AssertionError(
        f'Expected {expected} clients, got {broadcaster.client_count()}'
    )


def test_tcp_broadcaster_delivers_jsonl_to_one_client() -> None:
    """One connected TCP client should receive exactly one JSONL record."""
    broadcaster = TcpAlertBroadcaster(
        host='127.0.0.1',
        port=0,
        queue_size=20,
    )
    broadcaster.start()
    client = socket.create_connection(
        ('127.0.0.1', broadcaster.port),
        timeout=2.0,
    )
    client.settimeout(2.0)

    try:
        _wait_for_client_count(broadcaster, 1)
        broadcaster.broadcast(
            '{"event":"RAISE","id":"motor","level":"WARN",'
            '"ttl":10.0,"msg":"hot","meta":{"temp":80},'
            '"timestamp_ns":123}'
        )
        payload = client.makefile('rb').readline()
        record = json.loads(payload)

        assert record['event'] == 'RAISE'
        assert record['id'] == 'motor'
        assert record['meta'] == {'temp': 80}
        assert payload.endswith(b'\n')
    finally:
        client.close()
        broadcaster.stop()


def test_tcp_broadcaster_delivers_jsonl_to_multiple_clients() -> None:
    """Every connected TCP client should receive the same JSONL record."""
    broadcaster = TcpAlertBroadcaster(
        host='127.0.0.1',
        port=0,
        queue_size=20,
    )
    broadcaster.start()
    clients = [
        socket.create_connection(
            ('127.0.0.1', broadcaster.port),
            timeout=2.0,
        )
        for _ in range(3)
    ]

    try:
        for client in clients:
            client.settimeout(2.0)
        _wait_for_client_count(broadcaster, 3)
        message = '{"event":"CLEAR","id":"motor","ttl":-1.0}'
        broadcaster.broadcast(message)

        received = []
        for client in clients:
            payload = client.makefile('rb').readline()
            received.append(json.loads(payload))

        assert received == [
            {'event': 'CLEAR', 'id': 'motor', 'ttl': -1.0},
            {'event': 'CLEAR', 'id': 'motor', 'ttl': -1.0},
            {'event': 'CLEAR', 'id': 'motor', 'ttl': -1.0},
        ]
    finally:
        for client in clients:
            client.close()
        broadcaster.stop()


def test_alert_event_encoding_is_flat_jsonl_record() -> None:
    """Listener events should encode flat JSON with a nanosecond timestamp."""
    message = encode_alert_event(
        Event.UPDATE,
        Alert(
            id='motor',
            level=Level.ERR,
            ttl=20.0,
            msg='temperature rising',
            meta={'temperature': 90},
        ),
    )

    assert '\n' not in message
    record = json.loads(message)
    assert record['event'] == 'UPDATE'
    assert record['id'] == 'motor'
    assert record['level'] == 'ERR'
    assert record['ttl'] == 20.0
    assert record['msg'] == 'temperature rising'
    assert record['meta'] == {'temperature': 90}
    assert isinstance(record['timestamp_ns'], int)
