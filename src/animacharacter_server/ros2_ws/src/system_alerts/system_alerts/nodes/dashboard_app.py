"""NiceGUI web page for the system alert dashboard."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from nicegui import ui

from ..alert import Alert, Event, Level
from ..dashboard_state import DashboardState
from ..publisher import AlertPublisher


class AlertDashboardServer:
    """Create and run the browser dashboard for an alert dashboard node."""

    def __init__(
        self,
        state: DashboardState,
        publisher: AlertPublisher | None,
        host: str = '0.0.0.0',
        port: int = 8080,
    ) -> None:
        """Configure the dashboard and remember whether publishing is enabled."""
        if not isinstance(host, str) or not host:
            raise ValueError('host must be a non-empty string')
        if not isinstance(port, int) or isinstance(port, bool):
            raise TypeError('port must be an integer')
        if port < 1 or port > 65535:
            raise ValueError('port must be between 1 and 65535')
        self.state = state
        self.publisher = publisher
        self.host = host
        self.port = port
        self._thread: threading.Thread | None = None
        self._started = False

    def start(self) -> None:
        """
        Start NiceGUI on a daemon thread.

        ROS 2 owns the main process thread. NiceGUI runs in its own thread and
        polls the shared thread-safe dashboard state once per second.
        """
        if self._started:
            return
        self._started = True

        @ui.page('/')
        def dashboard_page() -> None:
            self._build_page()

        self._thread = threading.Thread(
            target=lambda: ui.run(
                host=self.host,
                port=self.port,
                reload=False,
                show=False,
                show_welcome_message=False,
            ),
            name='system-alert-dashboard',
            daemon=True,
        )
        self._thread.start()

    def _build_page(self) -> None:
        """Build one independent dashboard view for the current browser."""
        ui.dark_mode().disable()
        ui.add_css(
            """
            .system-alert-card .q-item__section--avatar .q-icon {
                font-size: 2rem;
            }
            .system-alert-card .q-item__label {
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }
            .system-alert-history {
                margin-left: 0;
                width: 100%;
            }
            """
        )
        ui.label('System Alerts').classes('text-h4 q-mb-md')

        active_snapshot: list[object] = []
        ttl_labels: dict[str, Any] = {}

        with ui.expansion(
            'Active Alerts',
            icon='notifications_active',
            value=False,
        ).classes('w-full'):
            active_container = ui.column().classes('w-full')
            ui.timer(
                1.0,
                lambda: self._refresh_active(
                    active_container,
                    active_snapshot,
                    ttl_labels,
                ),
                immediate=True,
            )
        history_snapshot: list[object] = []
        with ui.expansion('History', icon='history', value=False).classes('w-full'):
            history_container = ui.column().classes('w-full')
            ui.timer(
                1.0,
                lambda: self._refresh_history(history_container, history_snapshot),
                immediate=True,
            )
        ui.timer(
            1.0,
            lambda: self._refresh_ttl_labels(ttl_labels),
            immediate=True,
        )

        if self.publisher is not None:
            with ui.expansion('Alert Publisher', icon='send', value=False).classes('w-full'):
                self._build_publisher_panel()

    def _refresh_active(
        self,
        container: Any,
        snapshot: list[object],
        ttl_labels: dict[str, Any],
    ) -> None:
        """Rebuild active cards when alert fields change, otherwise preserve TTL labels."""
        signature = self.state.get_active_signature()
        if tuple(snapshot) == signature:
            return
        snapshot.clear()
        snapshot.extend(signature)
        ttl_labels.clear()

        container.clear()
        records = self.state.get_active()
        with container:
            if not records:
                ui.label('No active alerts').classes('text-grey')
                return

            for record in records:
                alert = record.alert
                alert_level = Level(alert.level)
                icon, color = self._severity_icon_and_color(alert_level)
                summary = self._collapsed_alert_text(record)
                with ui.card().classes('w-full system-alert-card'):
                    expansion = ui.expansion(
                        summary,
                        icon=icon,
                        value=False,
                    ).classes('w-full')
                    expansion.props(f'icon-color="{color}"')
                    ttl_labels[alert.id] = expansion

                    with expansion:
                        ui.label(f'Message: {alert.msg}')
                        ui.label(
                            f'Received: {record.received_at.strftime("%Y-%m-%d %H:%M:%S")}'
                        )
                        ui.label(f'TTL setting: {alert.ttl}')

                        if alert.meta:
                            ui.table(
                                columns=[
                                    {'name': 'key', 'label': 'Key', 'field': 'key'},
                                    {'name': 'value', 'label': 'Value', 'field': 'value'},
                                ],
                                rows=[
                                    {'key': str(key), 'value': json.dumps(value)}
                                    for key, value in alert.meta.items()
                                ],
                                row_key='key',
                            ).classes('w-full')
                        else:
                            ui.label('Meta: {}').classes('text-grey')

    def _refresh_ttl_labels(self, ttl_labels: dict[str, Any]) -> None:
        """Update one-second remaining TTL text for the browser view."""
        records = {
            record.alert.id: record
            for record in self.state.get_active()
        }
        for alert_id, expansion in list(ttl_labels.items()):
            record = records.get(alert_id)
            if record is None:
                ttl_labels.pop(alert_id, None)
            else:
                expansion.set_text(self._collapsed_alert_text(record))

    def _refresh_history(
        self,
        container: Any,
        snapshot: list[object],
    ) -> None:
        """Rebuild the history table only when history entries change."""
        entries = self.state.get_history()
        signature = tuple(
            (
                entry.timestamp,
                entry.event,
                entry.alert.id,
                entry.alert.level,
                entry.alert.msg,
                entry.alert.meta,
            )
            for entry in entries
        )
        if tuple(snapshot) == signature:
            return
        snapshot.clear()
        snapshot.extend(signature)

        container.clear()
        with container:
            if not entries:
                ui.label('No alert events yet').classes('text-grey')
                return

            table = ui.table(
                columns=[
                    {'name': 'time', 'label': 'Time', 'field': 'time', 'align': 'left'},
                    {'name': 'event', 'label': 'Event', 'field': 'event', 'align': 'left'},
                    {'name': 'id', 'label': 'Alert ID', 'field': 'id', 'align': 'left'},
                    {'name': 'level', 'label': 'Level', 'field': 'level', 'align': 'left'},
                    {'name': 'message', 'label': 'Message', 'field': 'message', 'align': 'left'},
                    {'name': 'meta', 'label': 'Meta', 'field': 'meta', 'align': 'left'},
                ],
                rows=[
                    {
                        'time': entry.timestamp.strftime('%H:%M:%S'),
                        'event': entry.event.name,
                        'id': entry.alert.id,
                        'level': Level(entry.alert.level).name,
                        'message': entry.alert.msg,
                        'meta': json.dumps(entry.alert.meta),
                        'event_color': self._event_color(entry.event),
                        'level_color': self._severity_color(
                            Level(entry.alert.level)
                        ),
                    }
                    for entry in reversed(entries)
                ],
                row_key='time',
                pagination=20,
            ).classes('w-full system-alert-history')
            table.props('separator=horizontal')
            table.add_slot(
                'body-cell-event',
                """
                <q-td :props="props">
                    <span :style="{color: props.row.event_color}"
                          class="text-weight-bold">
                        {{ props.value }}
                    </span>
                </q-td>
                """,
            )
            table.add_slot(
                'body-cell-level',
                """
                <q-td :props="props">
                    <span :style="{color: props.row.level_color}"
                          class="text-weight-bold">
                        {{ props.value }}
                    </span>
                </q-td>
                """,
            )

    def _build_publisher_panel(self) -> None:
        """Build a small direct-action form for dashboard debugging."""
        publisher = self.publisher
        if publisher is None:
            return

        with ui.grid(columns='repeat(auto-fit, minmax(220px, 1fr))').classes(
            'w-full gap-4'
        ):
            alert_id = ui.input('Alert ID', value='test-alert')
            level = ui.select(
                options=['INFO', 'WARN', 'ERR', 'FATAL'],
                value='INFO',
                label='Level',
            )
            ttl = ui.number('TTL seconds (-1 = infinite)', value=-1.0)
            msg = ui.input('Message', value='Test alert')
            meta = ui.textarea('Meta JSON', value='{}').classes('w-full')

        def raise_alert() -> None:
            try:
                parsed_meta = json.loads(meta.value or '{}')
                if not isinstance(parsed_meta, dict):
                    raise ValueError('Meta JSON must be an object')
                alert_level = Level[level.value]
                alert = Alert(
                    id=alert_id.value or '',
                    level=alert_level,
                    ttl=float(ttl.value if ttl.value is not None else -1.0),
                    msg=msg.value or '',
                    meta=parsed_meta,
                )
                publisher.raise_alert(alert)
                ui.notify('Alert raised', type='positive')
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                ui.notify(str(exc), type='negative')

        def clear_alert() -> None:
            try:
                alert_id_value = alert_id.value or ''
                if not alert_id_value:
                    raise ValueError('Alert ID must not be empty')
                publisher.clear(alert_id_value)
                ui.notify('Clear requested', type='warning')
            except (TypeError, ValueError) as exc:
                ui.notify(str(exc), type='negative')

        with ui.row():
            ui.button('Raise', on_click=raise_alert).props('color=primary')
            ui.button('Clear', on_click=clear_alert).props('color=negative')

    @staticmethod
    def _severity_icon_and_color(level: Level) -> tuple[str, str]:
        """Map a severity level to an icon and Tailwind-style text color."""
        if level == Level.INFO:
            return 'info', '#2563eb'
        if level == Level.WARN:
            return 'warning', '#d97706'
        if level == Level.ERR:
            return 'error', '#dc2626'
        return 'dangerous', '#db2777'

    @staticmethod
    def _ttl_text(record: Any) -> str:
        """Format the remaining ttl shown in an active alert card."""
        if record.expires_at_monotonic is None:
            return 'TTL: Infinite'
        remaining = max(0.0, record.expires_at_monotonic - time.monotonic())
        return f'TTL: {remaining:.1f}s'

    @staticmethod
    def _collapsed_alert_text(record: Any) -> str:
        """Format the single-line text shown in a collapsible alert card."""
        alert = record.alert
        meta = (
            f'Meta: {json.dumps(alert.meta, separators=(",", ":"))}'
            if alert.meta
            else 'Meta: {}'
        )
        ttl = AlertDashboardServer._ttl_text(record)
        return (
            f'{Level(alert.level).name}'
            f' - {alert.id} - {ttl} - Msg: {alert.msg} - {meta}'
        )

    @staticmethod
    def _severity_color(level: Level) -> str:
        """Return a browser CSS color for an alert severity level."""
        return AlertDashboardServer._severity_icon_and_color(level)[1]

    @staticmethod
    def _event_color(event: Event) -> str:
        """Return a browser CSS color for a history event."""
        if event.name == 'RAISE':
            return '#16a34a'
        if event.name == 'UPDATE':
            return '#2563eb'
        if event.name == 'CLEAR':
            return '#6b7280'
        return '#d97706'
