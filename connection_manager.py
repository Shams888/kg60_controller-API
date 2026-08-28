"""
Connection lifecycle for the KG60 Modbus TCP link.

Split out of kg60_controller.py so that "is the socket up" is handled in
exactly one place, independently of any single read/write command.

The core idea: connect() starts a background thread that keeps checking
the link and reconnecting for as long as the manager is running. It NEVER
gives up - there is no attempt limit - it only caps the DELAY between
attempts (see _delay_after) so a long outage never makes recovery slower
to notice than that cap.

A connection goes down in two different ways, handled differently on
purpose:

  - disconnect() - YOU asked for this. Stops the background thread for
    good. Nothing reconnects after this until connect() is called again.

  - drop(reason) - something went wrong mid-command (bad response,
    timeout, cable bump). Closes the socket and does nothing else. The
    background thread - already running - notices on its next check
    (within SUPERVISOR_CHECK_INTERVAL_S) and starts recovering on its
    own. drop() never tries to reconnect itself, and never touches the
    background thread, on purpose: only one piece of code ever dials a
    new connection, which is what keeps this from ending up in an
    unknown state with two things trying to connect/close at once.

Every state change is logged, since this is the one part of the app
where "what actually happened, in what order" matters most when
something is wrong with the real hardware in the field.
"""

import threading

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusException


# How often the background thread checks whether the link is still up.
SUPERVISOR_CHECK_INTERVAL_S = 0.5

# Reconnect delay after failed attempt N is (1 + N) seconds, capped at
# reconnect_max_delay_s so a long outage never makes recovery slower to
# notice than that cap.
RECONNECT_BASE_DELAY_S = 1.0
DEFAULT_RECONNECT_MAX_DELAY_S = 10.0


class ConnectionManager:
    """Owns the Modbus TCP client and its connection lifecycle."""

    def __init__(
        self,
        ip,
        port,
        timeout,
        *,
        logger,
        reconnect_max_delay_s=DEFAULT_RECONNECT_MAX_DELAY_S,
    ):
        self.ip = ip
        self.port = port
        self.timeout = timeout
        self.logger = logger
        self.reconnect_max_delay_s = reconnect_max_delay_s

        self.client = ModbusTcpClient(ip, port=port, timeout=timeout)

        # Guards every connect / close / is-connected check so the
        # background thread and a command's own one-shot reconnect can
        # never touch the socket at the same instant.
        self._lock = threading.RLock()

        # Set by disconnect(). While set: drop() is a no-op and the
        # background thread's loop exits. Cleared again by connect().
        self._user_disconnect = threading.Event()

        self._supervisor_thread = None

        self.logger.debug(
            "ConnectionManager created for {}:{} "
            "(timeout={}s, reconnect_max_delay={}s)",
            ip, port, timeout, reconnect_max_delay_s,
        )

    # ================================================================
    # PUBLIC
    # ================================================================

    def connect(self):
        """
        One immediate connection attempt, then hand ongoing recovery to a
        background thread - which keeps running whether or not this
        first attempt succeeds.

        Returns True only if that first, immediate attempt succeeded.
        A False return does not mean "broken" - the background thread is
        already working on it.
        """

        self._user_disconnect.clear()

        ok = self.try_connect_once()

        if ok:
            self.logger.success(
                "Connected to KG60 at {}:{}", self.ip, self.port,
            )
        else:
            self.logger.warning(
                "Not connected to KG60 at {}:{} yet - background "
                "reconnector will keep trying",
                self.ip, self.port,
            )

        self._start_supervisor()
        return ok

    def try_connect_once(self):
        """
        A single, no-retry connection attempt.

        Safe to call any time: if already connected, returns True
        immediately without touching the socket again.
        """

        with self._lock:
            if self._is_connected_unlocked():
                return True

            self.logger.debug(
                "Opening Modbus TCP socket to {}:{}", self.ip, self.port,
            )

            try:
                ok = bool(self.client.connect())
            except (ModbusException, ConnectionException, OSError) as exc:
                self.logger.error(
                    "Connect attempt to {}:{} raised: {}",
                    self.ip, self.port, exc,
                )
                return False

            if ok:
                self.logger.debug(
                    "Modbus TCP socket open at {}:{}", self.ip, self.port,
                )
            else:
                self.logger.debug(
                    "Modbus TCP socket failed at {}:{}", self.ip, self.port,
                )

            return ok

    def is_connected(self):
        with self._lock:
            return self._is_connected_unlocked()

    def disconnect(self):
        """
        Graceful, user-requested shutdown.

        Stops the background reconnector for good - nothing will try to
        reconnect after this until connect() is called again.
        """

        self.logger.info(
            "disconnect() requested for {}:{}", self.ip, self.port,
        )
        self._user_disconnect.set()
        self._stop_supervisor()
        self._close_socket("user disconnect")
        self.logger.success(
            "Disconnected from KG60 at {}:{}", self.ip, self.port,
        )

    def drop(self, reason):
        """
        Something went wrong mid-command. Close the socket and do nothing
        else - the background thread (already running) notices on its
        next check and starts recovering on its own.
        """

        if self._user_disconnect.is_set():
            self.logger.debug(
                "drop() ignored ({}) - user disconnect already in progress",
                reason,
            )
            return

        self.logger.warning("Dropping KG60 connection: {}", reason)
        self._close_socket(reason)

    # ================================================================
    # INTERNAL
    # ================================================================

    def _is_connected_unlocked(self):
        try:
            return bool(self.client.connected)
        except Exception as exc:
            self.logger.error("Failed to read client.connected: {}", exc)
            return False

    def _close_socket(self, reason):
        with self._lock:
            self.logger.debug(
                "Closing Modbus TCP socket to {}:{} ({})",
                self.ip, self.port, reason,
            )
            try:
                self.client.close()
            except Exception as exc:
                self.logger.error(
                    "Error while closing socket to {}:{}: {}",
                    self.ip, self.port, exc,
                )

    def _delay_after(self, attempt):
        """Seconds to wait after a failed reconnect attempt (1-based),
        capped at reconnect_max_delay_s so backoff never grows past it."""
        return min(RECONNECT_BASE_DELAY_S + float(attempt), self.reconnect_max_delay_s)

    def _start_supervisor(self):
        if self._supervisor_thread is not None and self._supervisor_thread.is_alive():
            self.logger.debug("Reconnect supervisor already running")
            return

        self._supervisor_thread = threading.Thread(
            target=self._supervise,
            name="kg60-reconnect",
            daemon=True,
        )
        self._supervisor_thread.start()
        self.logger.info(
            "Reconnect supervisor started for {}:{} "
            "(checks every {}s, max delay {}s, never gives up)",
            self.ip, self.port, SUPERVISOR_CHECK_INTERVAL_S, self.reconnect_max_delay_s,
        )

    def _stop_supervisor(self):
        thread = self._supervisor_thread
        if thread is None:
            return

        self.logger.debug("Stopping reconnect supervisor")
        # _user_disconnect is already set by disconnect() above, before
        # this runs. The thread's waits are Event.wait() calls, which
        # return immediately once the event is set - even if the thread
        # is already in the middle of waiting out a backoff delay. So
        # this join should return quickly, not after a full delay.
        thread.join(timeout=self.timeout + 1.0)

        if thread.is_alive():
            self.logger.warning(
                "Reconnect supervisor did not stop within {:.1f}s",
                self.timeout + 1.0,
            )
        else:
            self.logger.info("Reconnect supervisor stopped")

        self._supervisor_thread = None

    def _supervise(self):
        self.logger.debug("Reconnect supervisor loop entered")
        attempt = 0

        while not self._user_disconnect.wait(SUPERVISOR_CHECK_INTERVAL_S):
            if self.is_connected():
                attempt = 0
                continue

            attempt += 1
            self.logger.warning(
                "KG60 link at {}:{} is down - reconnect attempt {} "
                "(no attempt limit)",
                self.ip, self.port, attempt,
            )

            if self.try_connect_once():
                self.logger.success(
                    "Reconnected to KG60 at {}:{} after {} attempt(s)",
                    self.ip, self.port, attempt,
                )
                attempt = 0
                continue

            delay = self._delay_after(attempt)
            self.logger.warning(
                "Reconnect attempt {} to {}:{} failed - retrying in {:.1f}s",
                attempt, self.ip, self.port, delay,
            )

            if self._user_disconnect.wait(delay):
                self.logger.debug("Reconnect wait interrupted by disconnect()")
                return

        self.logger.debug(
            "Reconnect supervisor loop exiting (disconnect requested)"
        )
