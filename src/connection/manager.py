"""Owns KG60 Modbus TCP connect, reconnect, and graceful disconnect."""

import threading

from ..kg60.config import KG60Settings
from ..log import bind_component
from .client import close_client, create_client, open_client
from .retry import ReconnectPolicy
from .supervisor import ReconnectSupervisor


class ConnectionManager:
    """Single owner of the Modbus client and reconnect lifecycle."""

    def __init__(self, settings: KG60Settings, logger):
        self.logger = bind_component(logger, "connection")
        self.settings = settings
        self.policy = ReconnectPolicy(max_tries=settings.reconnect_max_tries)
        self.client = create_client(
            settings.ip, settings.port, settings.timeout, self.logger,
        )
        self._lock = threading.RLock()
        self._user_disconnect = threading.Event()
        self._supervisor = ReconnectSupervisor(self, self.logger, self.policy)
        self.logger.debug(
            "ConnectionManager created for {}:{} (reconnect_max_tries={})",
            settings.ip, settings.port, self.policy.max_tries,
        )

    @property
    def lock(self):
        return self._lock

    @property
    def user_disconnect_requested(self) -> bool:
        return self._user_disconnect.is_set()

    def is_connected(self) -> bool:
        try:
            return bool(self.client.connected)
        except Exception:
            self.logger.exception("Failed to read client.connected")
            return False

    def connect(self) -> bool:
        host = f"{self.settings.ip}:{self.settings.port}"
        self.logger.info("connect() -> manager connecting to {}", host)
        self._user_disconnect.clear()
        ok = self._connect_with_retries(self._user_disconnect)
        if ok and not self.user_disconnect_requested:
            self._supervisor.start()
            self.logger.success("Manager connected to {} and supervisor is running", host)
            return True
        if self.user_disconnect_requested:
            self.logger.info("Connect cancelled by graceful disconnect")
            self._close_socket()
            return False
        self.logger.error(
            "Manager failed to connect to {} after {} tries",
            host, self.policy.max_tries,
        )
        self._close_socket()
        return False

    def request_stop(self) -> None:
        self.logger.debug("User disconnect signaled; reconnect and I/O will abort")
        self._user_disconnect.set()

    def disconnect(self) -> None:
        host = f"{self.settings.ip}:{self.settings.port}"
        self.logger.info("Graceful disconnect requested for {}", host)
        self._user_disconnect.set()
        self._supervisor.stop()
        self._close_socket()
        self.logger.success("Graceful disconnect complete for {}", host)

    def drop(self, reason: str) -> None:
        """Close the socket after a comms error. Supervisor may reconnect."""
        if self.user_disconnect_requested:
            self.logger.debug("drop({}) ignored: user disconnect in progress", reason)
            return
        self.logger.warning("Dropping KG60 transport ({})", reason)
        self._close_socket()

    def try_connect_once(self) -> bool:
        with self._lock:
            return self._open()

    def reconnect_with_policy(self, stop_event: threading.Event) -> bool:
        return self._connect_with_retries(stop_event)

    def _close_socket(self) -> None:
        with self._lock:
            close_client(
                self.client, self.settings.ip, self.settings.port, self.logger,
            )

    def _open(self) -> bool:
        if self.is_connected():
            self.logger.debug("Already connected to {}:{}", self.settings.ip, self.settings.port)
            return True
        return open_client(
            self.client, self.settings.ip, self.settings.port, self.logger,
        )

    def _connect_with_retries(self, stop_event: threading.Event) -> bool:
        max_tries = self.policy.max_tries
        host = f"{self.settings.ip}:{self.settings.port}"
        for attempt in range(1, max_tries + 1):
            if stop_event.is_set():
                self.logger.info("Connect aborted by user at try {}/{}", attempt, max_tries)
                return False
            self.logger.debug("Connection attempt {}/{} to {}", attempt, max_tries, host)
            with self._lock:
                if self._open():
                    if attempt > 1:
                        self.logger.success("Connected on attempt {}/{}", attempt, max_tries)
                    return True
            if attempt >= max_tries:
                break
            delay = self.policy.delay_after(attempt)
            self.logger.warning(
                "Attempt {}/{} failed; waiting {:.1f}s (1s + {} tries)",
                attempt, max_tries, delay, attempt,
            )
            if stop_event.wait(delay):
                self.logger.info("Retry wait interrupted by user disconnect")
                return False
        self.logger.error("Exhausted {} connection attempts to {}", max_tries, host)
        return False
