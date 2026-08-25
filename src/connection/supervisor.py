"""Background thread that restores the KG60 link after unexpected drops."""

import threading

from ..kg60.constants import SUPERVISOR_CHECK_INTERVAL_S
from .retry import ReconnectPolicy


class ReconnectSupervisor:
    def __init__(self, manager, logger, policy: ReconnectPolicy):
        self._manager = manager
        self.logger = logger
        self.policy = policy
        self._stop = threading.Event()
        self._thread = None
        self._check_interval_s = SUPERVISOR_CHECK_INTERVAL_S

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.logger.debug("Reconnect supervisor already running")
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="kg60-reconnect",
            daemon=True,
        )
        self._thread.start()
        self.logger.info(
            "Reconnect supervisor started (max_tries={} check={}s)",
            self.policy.max_tries,
            self._check_interval_s,
        )

    def stop(self) -> None:
        self.logger.debug("Stopping reconnect supervisor")
        self._stop.set()
        thread = self._thread
        if thread is None:
            return

        thread.join(timeout=self._manager.settings.timeout + 1.0)
        if thread.is_alive():
            self.logger.warning(
                "Reconnect supervisor did not stop within {:.1f}s",
                self._manager.settings.timeout + 1.0,
            )
        else:
            self.logger.info("Reconnect supervisor stopped")
        self._thread = None

    def _run(self) -> None:
        self.logger.debug("Reconnect supervisor loop entered")
        while not self._stop.wait(self._check_interval_s):
            if self._manager.user_disconnect_requested:
                self.logger.debug("Supervisor exiting: user disconnect requested")
                return
            if self._manager.is_connected():
                continue
            self._restore()

        self.logger.debug("Reconnect supervisor loop exiting")

    def _restore(self) -> None:
        self.logger.warning(
            "KG60 disconnected unexpectedly - reconnecting (up to {} tries)",
            self.policy.max_tries,
        )
        restored = self._manager.reconnect_with_policy(self._stop)
        if restored:
            self.logger.success("Supervisor restored KG60 connection")
            return
        if self._stop.is_set() or self._manager.user_disconnect_requested:
            self.logger.info("Supervisor reconnect cancelled by user disconnect")
            return

        wait_s = self.policy.delay_after(self.policy.max_tries)
        self.logger.error(
            "Supervisor failed after {} tries; waiting {:.1f}s before another round",
            self.policy.max_tries,
            wait_s,
        )
        self._stop.wait(wait_s)
