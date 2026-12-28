# system_alerts

## Aim

`system_alerts` provides a small ROS 2 API for reporting and observing system
alerts. It replaces the earlier client/server architecture with two direct
components:

- `AlertPublisher` sends raise, update, and clear actions.
- `AlertListener` receives actions, maintains active alert state, and derives
  expiration events locally.

A node can create either component or both components. The publisher and
listener do not require a central server.

## Alert model

An `Alert` is an immutable Python dataclass with these fields:

- `id`: unique string identifier.
- `level`: `Level.INFO`, `Level.WARN`, `Level.ERR`, or `Level.FATAL`.
- `ttl`: lifetime in seconds. `-1` is infinite and `0` is a one-shot event.
- `msg`: human-readable alert text.
- `meta`: a JSON-compatible dictionary.

The alert dictionary is copied and validated as JSON. For example, nested
lists, dictionaries, strings, numbers, booleans, and `null` are supported.
Values that cannot be serialized as JSON, such as Python objects or `set`
instances, raise `ValueError` or `TypeError`.

## Publisher usage

```python
from system_alerts import Alert, AlertListener, AlertPublisher, Level

publisher = AlertPublisher(node)

alert = Alert(
    id="motor-overheat",
    level=Level.WARN,
    ttl=30.0,
    msg="Motor temperature is high",
    meta={"temperature": 82, "unit": "C"},
)

publisher.register_alert(alert)
publisher.raise_alert(alert)
# The registered template can also be addressed by id.
publisher.raise_alert("motor-overheat", ttl=20.0, level=Level.ERR)
publisher.clear("motor-overheat")
```

`raise_alert(alert, rate_limit=...)` and `raise_alert(id, rate_limit=...)` use
the same implementation. `rate_limit` is the minimum number of seconds between
successful calls for an alert id. `0` means no limit. Optional `ttl`, `level`,
`msg`, and `meta` keywords override the supplied or registered alert only for
that publication.

Python reserves the word `raise`, so `raise_` is a descriptive alias spelling
for `raise_alert`.

## Listener usage

```python
from system_alerts import AlertListener, Event


def on_alert_event(event: Event, alert) -> None:
    print(event, alert.id, alert.msg)


listener = AlertListener(node, callback=on_alert_event)
active = listener.get_active_alerts_table()
status = listener.get_active_statuses()
```

The callback receives `Event.RAISE`, `Event.UPDATE`, `Event.CLEAR`, or
`Event.EXPIRED`. `ttl=0` produces `RAISE` followed immediately by `EXPIRED`
and is not retained as active. `get_active_alerts`, `get_active_alerts_table`,
`get_active_statuses`, `get_alert`, and `is_alert_active` return local listener
state.

## ROS 2 implementation

Publishers and listeners use the `interfaces/AlertAction` message on the
default `/system_alerts` topic. The message contains an action number and the
alert fields. Metadata is a JSON text string on the ROS wire and is converted
back to a Python dictionary in `AlertListener`.

Alert actions are:

- raise: the alert id has become active.
- clear: the publisher explicitly requested removal.

Expiration is intentionally not an ROS action. Each listener records receive
time plus the alert ttl and schedules one timer for the nearest deadline.
When an update changes ttl, listeners cancel the old timer and schedule the
new deadline. This avoids polling and keeps expiration local to each listener.

## Contract failures

The package raises exceptions for invalid alert fields, unknown registered ids,
bad rate limits, invalid callbacks, malformed ROS metadata, and unsupported
action values. It does not silently drop invalid input or malformed messages.

## Alert dashboard

Start the dashboard as a ROS 2 node:

```bash
ros2 run system_alerts alert_dashboard
```

Then open `http://localhost:8080` in a browser. The node accepts these ROS
parameters:

- `topic`: alert action topic, default `/system_alerts`.
- `host`: web server bind host, default `0.0.0.0`.
- `port`: web server port, default `8080`.
- `enable_publisher`: show the direct Raise/Clear debugging panel.
- `history_limit`: maximum number of events retained, default `500`.

The dashboard also has a launch file:

```bash
ros2 launch system_alerts dashboard.launch.py
```

## Alert broadcaster

Start the outbound TCP broadcaster:

```bash
ros2 launch system_alerts alert_broadcaster.launch.py
```

Parameters:

- `topic`: alert action topic, default `/system_alerts`.
- `tcp_host`: listening host, default `0.0.0.0`.
- `tcp_port`: listening TCP port, default `9101`.
- `tcp_queue_size`: maximum queued JSONL records, default `1000`.

Each listener event is sent to every connected TCP client as one newline-
terminated JSON record. The timestamp is `timestamp_ns`, an integer Unix epoch
timestamp in nanoseconds. The transmitter is unidirectional; inbound TCP bytes
are ignored.

Active alerts show their current ttl locally in the browser. Expiration events
come from `AlertListener`; the web server does not independently publish or
clear alerts. Multiple browser sessions read the same in-memory dashboard state.
