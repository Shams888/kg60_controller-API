"""Retry a single Modbus command; reconnect policy stays in ConnectionManager."""

import time

from pymodbus.exceptions import ConnectionException, ModbusException

from ..log import bind_component

_RETRY = object()
_FAIL = object()


class CommandRetry:
    def __init__(self, connection, max_retries, retry_delay, logger, quiet=False):
        self.connection = connection
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.quiet = quiet
        self.logger = bind_component(logger, "modbus")

    def run(self, description, action):
        if not self.quiet:
            self.logger.debug(
                "Starting '{}' (max_retries={})",
                description,
                self.max_retries,
            )

        for attempt in range(1, self.max_retries + 1):
            outcome = self._attempt(description, action, attempt)
            if outcome is _FAIL:
                return None
            if outcome is not _RETRY:
                return outcome
            if attempt < self.max_retries:
                if not self.quiet:
                    self.logger.debug(
                        "Sleeping {:.1f}s before retrying '{}'",
                        self.retry_delay,
                        description,
                    )
                time.sleep(self.retry_delay)

        if not self.quiet:
            self.logger.error(
                "{} failed after {} attempts",
                description,
                self.max_retries,
            )
        return None

    def _attempt(self, description, action, attempt):
        if self.connection.user_disconnect_requested:
            self.logger.warning(
                "{} skipped - user disconnect requested ({}/{})",
                description,
                attempt,
                self.max_retries,
            )
            return _FAIL

        with self.connection.lock:
            if not self.connection.is_connected():
                self.logger.warning(
                    "{} - not connected, one-shot reconnect ({}/{})",
                    description,
                    attempt,
                    self.max_retries,
                )
                self.connection.try_connect_once()

            if not self.connection.is_connected():
                self.logger.warning(
                    "{} not sent - still disconnected ({}/{})",
                    description,
                    attempt,
                    self.max_retries,
                )
                return _RETRY

            try:
                result = action()
            except (ModbusException, ConnectionException, OSError) as exc:
                self.logger.error(
                    "{} communication error ({}/{}): {}",
                    description,
                    attempt,
                    self.max_retries,
                    exc,
                )
                self.connection.drop(f"{description}: {exc}")
                return _RETRY
            except Exception:
                self.logger.exception(
                    "{} unexpected error ({}/{})",
                    description,
                    attempt,
                    self.max_retries,
                )
                self.connection.drop(f"{description}: unexpected error")
                return _RETRY

        if result.isError():
            self.logger.error("{} rejected by KG60: {}", description, result)
            return _FAIL

        if not self.quiet:
            self.logger.debug("{} succeeded on attempt {}", description, attempt)
        return result
