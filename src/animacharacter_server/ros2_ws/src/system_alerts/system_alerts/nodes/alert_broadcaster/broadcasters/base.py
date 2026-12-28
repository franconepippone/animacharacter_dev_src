"""Common interface for outbound system alert broadcasters."""

from abc import ABC, abstractmethod


class AlertBroadcaster(ABC):
    """Send complete JSONL records to an outbound transport."""

    @abstractmethod
    def start(self) -> None:
        """Start the outbound transport."""
        raise NotImplementedError

    @abstractmethod
    def broadcast(self, jsonl_message: str) -> None:
        """
        Broadcast one JSON Lines record.

        Implementations must reject malformed or not-yet-string payloads rather
        than silently dropping them. The supplied string must not contain an
        embedded newline; implementations append exactly one newline on the wire.
        """
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        """Stop the transport and release all outbound connections."""
        raise NotImplementedError
