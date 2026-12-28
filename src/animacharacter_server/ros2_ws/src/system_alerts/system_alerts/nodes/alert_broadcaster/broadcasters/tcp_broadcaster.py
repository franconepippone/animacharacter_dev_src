"""Threaded TCP JSONL broadcaster implementation."""

from __future__ import annotations

import queue
import socket
import socketserver
import threading
from typing import Any

from .base import AlertBroadcaster


class _NullLogger:
    """Minimal logger fallback for standalone unit tests."""

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


class _ClientRegistry:
    """Thread-safe set of connected sockets for one TCP broadcaster."""

    def __init__(self, logger: Any) -> None:
        self._lock = threading.Lock()
        self._clients: set[socket.socket] = set()
        self._logger = logger

    def add(self, client: socket.socket) -> None:
        """Register a new connected client."""
        with self._lock:
            self._clients.add(client)
        peer = client.getpeername()
        self._logger.debug(
            f'TCP alert client connected: peer={peer}, '
            f'total_clients={len(self._clients)}'
        )
        self._logger.info(
            f'TCP alert client connected: peer={peer}, '
            f'total_clients={len(self._clients)}'
        )

    def discard(self, client: socket.socket) -> None:
        """Remove a client that disconnected or failed."""
        with self._lock:
            self._clients.discard(client)
        try:
            peer = client.getpeername()
        except OSError:
            peer = '<closed>'
        self._logger.debug(
            f'TCP alert client removed: peer={peer}, '
            f'total_clients={len(self._clients)}'
        )
        self._logger.info(
            f'TCP alert client disconnected: peer={peer}, '
            f'total_clients={len(self._clients)}'
        )

    def snapshot(self) -> tuple[socket.socket, ...]:
        """Return a stable snapshot of registered clients."""
        with self._lock:
            return tuple(self._clients)

    def close_all(self) -> None:
        """Close every registered client connection."""
        with self._lock:
            clients = tuple(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                peer = client.getpeername()
            except OSError:
                peer = '<closed>'
            self._logger.debug(
                'Closing TCP alert client during stop: '
                f'peer={peer}'
            )
            self._logger.info(
                f'TCP alert client disconnected during shutdown: peer={peer}'
            )
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass


class _TcpServer(socketserver.ThreadingTCPServer):
    """Threading TCP server that owns the broadcaster client registry."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[socketserver.BaseRequestHandler],
        registry: _ClientRegistry,
        logger: Any,
    ) -> None:
        self.registry = registry
        self.logger = logger
        super().__init__(address, handler)


class _TcpHandler(socketserver.BaseRequestHandler):
    """Keep a TCP client registered until it closes or sends EOF."""

    def handle(self) -> None:
        """Wait for peer disconnect while ignoring inbound bytes."""
        server = self.server
        if not isinstance(server, _TcpServer):
            raise RuntimeError('TcpAlertBroadcaster requires _TcpServer')
        client = self.request
        peer = client.getpeername()
        server.logger.debug(f'TCP alert handler started: peer={peer}')
        server.registry.add(client)
        try:
            while client.recv(4096):
                pass
        finally:
            server.registry.discard(client)
            server.logger.debug(f'TCP alert handler stopped: peer={peer}')


class TcpAlertBroadcaster(AlertBroadcaster):
    """
    Broadcast JSONL strings to multiple TCP clients.

    A bounded queue moves records from the ROS thread to one dispatcher thread.
    The built-in ThreadingTCPServer owns one handler thread per connection.
    Each handler only detects disconnects; all outbound writes are serialized by
    the dispatcher, avoiding socket writes from the ROS executor.
    """

    def __init__(
        self,
        host: str = '0.0.0.0',
        port: int = 9101,
        queue_size: int = 1000,
        logger: Any = None,
    ) -> None:
        """Validate settings and create transport state."""
        if not isinstance(host, str) or not host:
            raise ValueError('host must be a non-empty string')
        if not isinstance(port, int) or isinstance(port, bool):
            raise TypeError('port must be an integer')
        if port < 0 or port > 65535:
            raise ValueError('port must be between 0 and 65535')
        if not isinstance(queue_size, int) or isinstance(queue_size, bool):
            raise TypeError('queue_size must be an integer')
        if queue_size <= 0:
            raise ValueError('queue_size must be positive')

        self.host = host
        self.requested_port = port
        self.queue_size = queue_size
        self._logger = logger
        if self._logger is None:
            self._logger = _NullLogger()
        self._logger.debug(
            f'TCP alert broadcaster initialized: host={host}, '
            f'port={port}, queue_size={queue_size}'
        )
        self._registry = _ClientRegistry(self._logger)
        self._queue: queue.Queue[str | object] = queue.Queue(
            maxsize=queue_size
        )
        self._stop_token = object()
        self._server: _TcpServer | None = None
        self._server_thread: threading.Thread | None = None
        self._dispatcher_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._started = False

    @property
    def port(self) -> int:
        """Return the actual listening port, including ephemeral port zero."""
        with self._lock:
            if self._server is None:
                return self.requested_port
            return int(self._server.server_address[1])

    def start(self) -> None:
        """Start the TCP server and JSONL dispatcher threads."""
        with self._lock:
            if self._started:
                return
            self._server = _TcpServer(
                (self.host, self.requested_port),
                _TcpHandler,
                self._registry,
                self._logger,
            )
            self._started = True
        self._logger.info(
            f'TCP alert broadcaster listening: '
            f'host={self.host}, port={self.port}'
        )

        self._dispatcher_thread = threading.Thread(
            target=self._dispatch,
            name='tcp-alert-broadcaster',
            daemon=True,
        )
        self._server_thread = threading.Thread(
            target=self._serve,
            name='tcp-alert-server',
            daemon=True,
        )
        self._dispatcher_thread.start()
        self._server_thread.start()

    def broadcast(self, jsonl_message: str) -> None:
        """Queue one JSONL record for the dispatcher."""
        if not isinstance(jsonl_message, str):
            raise TypeError('jsonl_message must be a string')
        if '\n' in jsonl_message or '\r' in jsonl_message:
            raise ValueError('jsonl_message must contain one JSON record')
        if not self._started:
            raise RuntimeError('TCP broadcaster has not been started')
        try:
            self._queue.put_nowait(jsonl_message)
        except queue.Full as exc:
            self._logger.error(
                f'TCP alert queue full: size={self.queue_size}, '
                f'record_bytes={len(jsonl_message.encode("utf-8"))}'
            )
            raise RuntimeError('TCP broadcaster queue is full') from exc
        self._logger.debug(
            f'Queued TCP alert JSONL: bytes={len(jsonl_message.encode("utf-8"))}, '
            f'queue_size={self._queue.qsize()}'
        )

    def stop(self) -> None:
        """Stop dispatching and close the server and client sockets."""
        with self._lock:
            if not self._started:
                return
            self._started = False
            server = self._server
        self._logger.info(
            f'Stopping TCP alert broadcaster: '
            f'clients={len(self._registry.snapshot())}'
        )

        self._registry.close_all()
        if server is not None:
            server.shutdown()
            server.server_close()
        self._queue.put(self._stop_token)

        if self._dispatcher_thread is not None:
            self._dispatcher_thread.join(timeout=2.0)
        if self._server_thread is not None:
            self._server_thread.join(timeout=2.0)

    def client_count(self) -> int:
        """Return the current number of registered TCP clients."""
        return len(self._registry.snapshot())

    def _serve(self) -> None:
        """Run the built-in TCP server until shutdown."""
        if self._server is not None:
            self._server.serve_forever(poll_interval=0.1)

    def _dispatch(self) -> None:
        """Serialize queued records and send one JSONL line to every client."""
        while True:
            item = self._queue.get()
            try:
                if item is self._stop_token:
                    return
                if not isinstance(item, str):
                    raise RuntimeError('TCP broadcaster queue contained a bad item')
                payload = (item + '\n').encode('utf-8')
                clients = self._registry.snapshot()
                self._logger.debug(
                    f'Dispatching TCP alert JSONL: bytes={len(payload)}, '
                    f'clients={len(clients)}, content={item}'
                )
                for client in clients:
                    try:
                        client.sendall(payload)
                    except (OSError, BrokenPipeError):
                        try:
                            peer = client.getpeername()
                        except OSError:
                            peer = '<closed>'
                        self._logger.warning(
                            f'TCP alert send failed; removing client: '
                            f'peer={peer}'
                        )
                        self._registry.discard(client)
            finally:
                self._queue.task_done()
