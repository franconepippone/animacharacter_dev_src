"""NiceGUI web page for the system alert dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import platform
import socket
import threading
import time
from typing import Any

from nicegui import ui

from .dashboard_state import DashboardState
from ...alert import Alert, Event, Level
from ...publisher import AlertPublisher


class _NullLogger:
    """Minimal logger fallback for standalone dashboard tests."""

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


class AlertDashboardServer:
    """Create and run the browser dashboard for an alert dashboard node."""

    def __init__(
        self,
        state: DashboardState,
        publisher: AlertPublisher | None,
        host: str = '0.0.0.0',
        port: int = 8080,
        ros_info: dict[str, str] | None = None,
        logger: Any = None,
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
        defaults = {
            'ros_distro': os.environ.get('ROS_DISTRO', 'unknown'),
            'domain_id': os.environ.get('ROS_DOMAIN_ID', '0'),
            'node_name': 'unknown',
            'topic': 'unknown',
            'hostname': socket.gethostname(),
        }
        if ros_info:
            defaults.update(ros_info)
        self.ros_info = defaults
        self._logger = logger
        if self._logger is None:
            self._logger = _NullLogger()
        self._logger.info(
            f'Dashboard server configured: host={host}, port={port}, '
            f'publisher_enabled={publisher is not None}'
        )
        self._started_monotonic = time.monotonic()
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
        self._logger.info(
            f'Starting NiceGUI dashboard thread: host={self.host}, '
            f'port={self.port}'
        )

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
        with ui.row().classes('w-full items-center gap-3 q-mb-md'):
            ui.label('System Alerts').classes('text-h4')
            ui.badge(
                f'ROS 2 {self.ros_info.get("ros_distro", "unknown")}',
                color='#4b5563',
                text_color='white',
            )
            ui.badge(
                f'Node {self.ros_info.get("node_name", "unknown")}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.badge(
                f'PID {os.getpid()}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.badge(
                f'Domain {self.ros_info.get("domain_id", "unknown")}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.badge(
                f'Topic {self.ros_info.get("topic", "unknown")}',
                color='#e5e7eb',
                text_color='#111827',
            )
            uptime_label = ui.badge(
                f'Uptime {self._format_uptime()}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.badge(
                f'{platform.system()} {platform.machine()}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.badge(
                f'Host {socket.gethostname()}',
                color='#e5e7eb',
                text_color='#111827',
            )
            ui.timer(
                1.0,
                lambda: uptime_label.set_text(
                    f'Uptime {self._format_uptime()}'
                ),
            )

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
        history_pagination: dict[str, object] = {
            'rowsPerPage': 20,
            'page': 1,
        }
        with ui.expansion('History', icon='history', value=False).classes('w-full'):
            history_container = ui.column().classes('w-full')
            ui.timer(
                1.0,
                lambda: self._refresh_history(
                    history_container,
                    history_snapshot,
                    history_pagination,
                ),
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
        self._logger.debug(
            f'Dashboard refreshing active alerts: '
            f'snapshot_changed={tuple(snapshot) != signature}, '
            f'active_count={len(signature)}'
        )
        if tuple(snapshot) == signature:
            return
        snapshot.clear()
        snapshot.extend(signature)
        ttl_labels.clear()

        container.clear()
        records = tuple(
            sorted(
                self.state.get_active(),
                key=lambda record: (
                    -int(record.alert.level),
                    record.alert.id,
                ),
            )
        )
        with container:
            if not records:
                ui.label('No active alerts').classes('text-grey')
                return

            for record in records:
                alert = record.alert
                alert_level = Level(alert.level)
                icon, color = self._severity_icon_and_color(alert_level)
                with ui.card().classes(
                    'w-full system-alert-card p-0 gap-0'
                ):
                    expansion = ui.expansion(
                        value=False,
                    ).classes('w-full')
                    with expansion.add_slot('header'):
                        with ui.row().classes(
                            'w-full items-center no-wrap gap-3 p-2'
                        ):
                            ui.avatar(
                                icon,
                                color=color,
                                text_color='white',
                                size='2.25rem',
                            )
                            with ui.column().classes(
                                'flex-1 min-w-0 gap-1'
                            ):
                                with ui.row().classes(
                                    'items-center gap-2 min-w-0'
                                ):
                                    ui.badge(
                                        alert_level.name,
                                        color=color,
                                        text_color=(
                                            'black'
                                            if alert_level == Level.WARN
                                            else 'white'
                                        ),
                                    )
                                    ui.icon('schedule').classes('text-grey')
                                    ttl_label = ui.label(
                                        self._ttl_text(record)
                                    ).classes('text-grey text-caption')
                                    ttl_labels[alert.id] = ttl_label
                                with ui.row().classes(
                                    'w-full items-baseline gap-3 min-w-0'
                                ):
                                    ui.label(alert.id).classes(
                                        'font-bold truncate flex-none text-sm'
                                    )
                                    ui.label(
                                        alert.msg
                                    ).classes(
                                        'flex-1 min-w-0 ml-4 truncate '
                                        'text-black text-sm'
                                    )
                            meta_preview = self._meta_preview(alert.meta)
                            ui.label(meta_preview).classes(
                                'w-72 max-w-[28%] truncate '
                                'text-grey text-caption'
                            )

                    with expansion:
                        ui.separator()
                        copy_fields = [
                            ('Alert ID', alert.id),
                            ('Message', alert.msg),
                            (
                                'Timestamp',
                                self._format_timestamp_ns(
                                    record.received_at_ns
                                ),
                            ),
                        ]

                        ui.label('Alert details').classes(
                            'text-base font-medium mb-1'
                        )
                        for label, value in copy_fields:
                            self._copyable_field(label, value)

                        ui.label('Meta (JSON)').classes(
                            'text-base font-medium mt-3 mb-1'
                        )
                        self._copyable_field(
                            'Meta',
                            alert.meta,
                        )

    def _refresh_ttl_labels(self, ttl_labels: dict[str, Any]) -> None:
        """Update one-second remaining TTL text for the browser view."""
        records = {
            record.alert.id: record
            for record in self.state.get_active()
        }
        for alert_id, ttl_label in list(ttl_labels.items()):
            record = records.get(alert_id)
            if record is None:
                ttl_labels.pop(alert_id, None)
            else:
                ttl_label.set_text(self._ttl_text(record))

    def _refresh_history(
        self,
        container: Any,
        snapshot: list[object],
        pagination_state: dict[str, object],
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
                entry.alert.ttl,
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
                    {'name': 'ttl', 'label': 'TTL', 'field': 'ttl', 'align': 'left'},
                    {'name': 'message', 'label': 'Message', 'field': 'message', 'align': 'left'},
                    {'name': 'meta', 'label': 'Meta', 'field': 'meta', 'align': 'left'},
                ],
                rows=[
                    {
                        'time': self._format_timestamp_ns(
                            entry.timestamp_ns
                        ),
                        'event': entry.event.name,
                        'id': entry.alert.id,
                        'level': Level(entry.alert.level).name,
                        'ttl': self._format_history_ttl(entry.alert.ttl),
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
                pagination=dict(pagination_state),
                on_pagination_change=lambda event: pagination_state.update(
                    event.value
                ),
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
                self._logger.debug(
                    f'Dashboard publisher raise requested: id={alert.id}, '
                    f'level={Level(alert.level).name}, ttl={alert.ttl}, msg={alert.msg}, '
                    f'meta={alert.meta}'
                )
                published = publisher.raise_alert(alert)
                self._logger.debug(
                    f'Dashboard publisher raise result: id={alert.id}, '
                    f'published={published}'
                )
                ui.notify('Alert raised', type='positive')
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                self._logger.error(
                    f'Dashboard publisher raise failed: error={exc}'
                )
                ui.notify(str(exc), type='negative')

        def clear_alert() -> None:
            try:
                alert_id_value = alert_id.value or ''
                if not alert_id_value:
                    raise ValueError('Alert ID must not be empty')
                self._logger.debug(
                    f'Dashboard publisher clear requested: id={alert_id_value}'
                )
                publisher.clear(alert_id_value)
                ui.notify('Clear requested', type='warning')
            except (TypeError, ValueError) as exc:
                self._logger.error(
                    f'Dashboard publisher clear failed: error={exc}'
                )
                ui.notify(str(exc), type='negative')

        with ui.row():
            ui.button('Raise', on_click=raise_alert).props('color=primary')
            ui.button('Clear', on_click=clear_alert).props('color=negative')

    @staticmethod
    def _severity_icon_and_color(level: Level) -> tuple[str, str]:
        """Map a severity level to an icon and Tailwind-style text color."""
        if level == Level.INFO:
            return 'info', '#94a3b8'
        if level == Level.WARN:
            return 'warning', '#eab308'
        if level == Level.ERR:
            return 'error', '#c2410c'
        return 'dangerous', '#991b1b'

    @staticmethod
    def _ttl_text(record: Any) -> str:
        """Format the remaining ttl shown in an active alert card."""
        if record.expires_at_monotonic is None:
            return 'TTL: Infinite'
        remaining = max(0.0, record.expires_at_monotonic - time.monotonic())
        return f'TTL: {AlertDashboardServer._format_hms(remaining)}'

    @staticmethod
    def _format_hms(seconds: float) -> str:
        """Format a number of seconds as H:MM:SS."""
        whole_seconds = max(0, int(seconds))
        hours, remainder = divmod(whole_seconds, 3600)
        minutes, remaining_seconds = divmod(remainder, 60)
        return f'{hours:d}:{minutes:02d}:{remaining_seconds:02d}'

    @staticmethod
    def _format_history_ttl(ttl: float) -> str:
        """Format a received alert TTL without making it live."""
        if ttl == -1.0:
            return 'Infinite'
        return AlertDashboardServer._format_hms(ttl)

    def _format_uptime(self) -> str:
        """Format the dashboard process uptime as a short human-readable value."""
        elapsed = max(0.0, time.monotonic() - self._started_monotonic)
        hours, remainder = divmod(int(elapsed), 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f'{hours:d}h {minutes:02d}m {seconds:02d}s'
        if minutes:
            return f'{minutes:d}m {seconds:02d}s'
        return f'{seconds:d}s'

    @staticmethod
    def _meta_preview(meta: Any) -> str:
        """Format a compact one-line preview of alert metadata."""
        if not meta:
            return 'meta: {}'
        entries = [
            f'{key}: {json.dumps(value, ensure_ascii=False)}'
            for key, value in meta.items()
        ]
        return f'meta: {" | ".join(entries)}'

    @staticmethod
    def _copyable_field(label: str, value: object) -> None:
        """Render a field:value row that copies the complete raw value."""
        copy_text = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, indent=2)
        )
        display_text = (
            copy_text
            if isinstance(copy_text, str)
            else str(copy_text)
        )

        def copy_value() -> None:
            try:
                ui.clipboard.write(copy_text)
                ui.notify(f'Copied {label}', type='positive')
                copy_icon.set_name('check')
                ui.timer(
                    1.5,
                    lambda: copy_icon.set_name('content_copy'),
                    once=True,
                )
            except Exception:
                ui.notify('Copy failed', type='negative')

        with ui.row().classes(
            'max-w-3xl w-fit items-start gap-2 mb-1 px-3 py-2 rounded '
            'hover:bg-gray-100 cursor-pointer'
        ) as row:
            ui.label(f'{label}:').classes(
                'w-28 flex-none text-grey text-sm'
            )
            value_classes = 'flex-1 min-w-0 text-sm'
            if label == 'Meta':
                value_classes += ' whitespace-pre-wrap break-words font-mono'
            else:
                value_classes += ' break-all'
            ui.label(display_text).classes(value_classes)
            copy_icon = ui.icon('content_copy', size='1rem').classes(
                'text-grey flex-none'
            )
            row.tooltip('Click to copy')
            row.on('click', copy_value)

    @staticmethod
    def _format_timestamp_ns(timestamp_ns: int) -> str:
        """Format an epoch-nanosecond timestamp with nine fractional digits."""
        seconds, nanoseconds = divmod(timestamp_ns, 1_000_000_000)
        timestamp = datetime.fromtimestamp(
            seconds,
            tz=timezone.utc,
        ).astimezone()
        return (
            timestamp.strftime('%Y-%m-%d %H:%M:%S')
            + f'.{nanoseconds:09d}'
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
