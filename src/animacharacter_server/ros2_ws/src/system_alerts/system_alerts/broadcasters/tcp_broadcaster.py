"""Threaded TCP JSONL broadcaster implementation."""

from __future__ import annotations

import queue
import socket
import socketserver
import threading

from .base import AlertBroadcaster


class _ClientRegistry:
    """Thread-safe set of connected sockets for one TCP broadcaster."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: set[socket.socket] = set()

    def add(self, client: socket.socket) -> None:
        """Register a new connected client."""
        with self._lock:
            self._clients.add(client)

    def discard(self, client: socket.socket) -> None:
        """Remove a client that disconnected or failed."""
        with self._lock:
            self._clients.discard(client)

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
    ) -> None:
        self.registry = registry
        super().__init__(address, handler)


class _TcpHandler(socketserver.BaseRequestHandler):
    """Keep a TCP client registered until it closes or sends EOF."""

    def handle(self) -> None:
        """Wait for peer disconnect while ignoring inbound bytes."""
        server = self.server
        if not isinstance(server, _TcpServer):
            raise RuntimeError('TcpAlertBroadcaster requires _TcpServer')
        client = self.request
        server.registry.add(client)
        try:
            while client.recv(4096):
                pass
        finally:
            server.registry.discard(client)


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
        self._registry = _ClientRegistry()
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
            )
            self._started = True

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
            raise RuntimeError('TCP broadcaster queue is full') from exc

    def stop(self) -> None:
        """Stop dispatching and close the server and client sockets."""
        with self._lock:
            if not self._started:
                return
            self._started = False
            server = self._server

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
                for client in self._registry.snapshot():
                    try:
                        client.sendall(payload)
                    except (OSError, BrokenPipeError):
                        self._registry.discard(client)
            finally:
                self._queue.task_done()
