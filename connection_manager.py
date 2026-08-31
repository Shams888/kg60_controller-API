"""
Connection lifecycle for the KG60 Modbus TCP link.

Split out of kg60_controller.py so that "is the socket up" is handled in
exactly one place, independently of any single read/write command.

The core idea: connect() starts a background thread that keeps checking
the link and reconnecting for as long as the manager is running. It NEVER
gives up - there is no attempt limit - it only caps the DELAY between
attempts (see _delay_after) so a long outage never makes recovery slower
to notice than that cap.

A connection goes down a few different ways:

  - disconnect() - YOU asked for this. Stops the background thread for
    good. Nothing reconnects, and no new transaction runs, after this -
    until connect() is called again.

  - a communication failure inside execute() (bad response, timeout,
    cable bump) - execute() closes the socket itself, atomically,
    under the same lock the failed transaction was running under, then
    re-raises. The background thread - already running - notices on
    its next check (within SUPERVISOR_CHECK_INTERVAL_S) and starts
    recovering on its own. This is the normal path for a mid-command
    failure; nothing else needs to call drop() for it (see execute()'s
    own docstring for why calling drop() again afterwards is actually
    unsafe).

  - drop(reason) - a manual/diagnostic "force this connection down
    right now," for a caller that wants to invalidate the current
    socket outside of a failed transaction. Closes the socket and does
    nothing else. drop() never tries to reconnect itself, and never
    touches the background thread, on purpose: only one piece of code
    ever dials a new connection, which is what keeps this from ending
    up in an unknown state with two things trying to connect/close at
    once.

Hardened after review (second pass). Three things changed from the first
version, each closing a real race:

  1. `_stopped` (an Event) now has exactly ONE meaning everywhere it's
     checked: "nothing is allowed to use or create this connection right
     now." It starts SET - nothing has connect()ed yet - so a stray read
     before the first connect() can't quietly open a connection, and
     disconnect() sets it so a read after disconnect() can't quietly
     reopen one. connect() is the only thing that clears it.

  2. Nothing outside this class touches the Modbus client directly
     anymore (`_client` is private). Every transaction goes through
     execute(), which shares the same lock as connect/close, so a
     read/write can never overlap a reconnect attempt or a shutdown.
     That's what actually makes the locking guarantee real, rather than
     covering only connect/close and leaving every read/write to race
     against them.

  3. A supervisor thread that's still alive after disconnect()'s join
     timeout is never forgotten about - the reference is only cleared
     once it has genuinely stopped, and connect() explicitly refuses to
     start a new lifecycle while an old supervisor is still winding down,
     rather than silently letting two generations overlap.

Every state change is logged, since this is the one part of the app
where "what actually happened, in what order" matters most when
something is wrong with the real hardware in the field.
"""

import threading
import time

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusException


# How often the background thread checks whether the link is still up.
SUPERVISOR_CHECK_INTERVAL_S = 0.5

# Reconnect delay after failed attempt N is N seconds, capped at
# reconnect_max_delay_s: 1, 2, 3, 4, 5, 5, 5, ... (with the 5s default).
DEFAULT_RECONNECT_MAX_DELAY_S = 5.0

# KG60-specific: real-hardware investigation (three controlled tests -
# a bare pymodbus script with no wrapper reproduced it, a persistent
# socket stayed fine for reads 2-20 with no reconnect, and every
# tested non-zero delay from 0.05s up prevented it) found that the
# KG60 sometimes completes the TCP handshake slightly before its
# Modbus application layer is ready to answer the first request on
# that socket. Waiting this long after a successful connect(), before
# treating the socket as usable, absorbs that gap. This is a
# device-specific constant, not a general Modbus TCP requirement.
POST_CONNECT_SETTLE_S = 0.2


class ConnectionManager:
    """Owns the Modbus TCP client and its connection lifecycle.

    Nothing outside this class ever touches the Modbus client directly -
    every transaction goes through execute(). See the module docstring
    for why.
    """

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

        # Private on purpose (see module docstring, point 2). retries=0:
        # our own _with_retry() in kg60_controller.py owns the retry
        # count. Without this, pymodbus retries a failed transaction
        # internally (3 times by default) UNDERNEATH our own retry loop,
        # silently multiplying how long one failed command actually
        # takes to give up.
        self._client = ModbusTcpClient(ip, port=port, timeout=timeout, retries=0)

        # Guards every connect / close / execute / is-connected check so
        # a background reconnect, a command's transaction, and a
        # shutdown can never touch the client at the same instant.
        self._lock = threading.RLock()

        # Separate from _lock on purpose: this one only serializes
        # connect() against disconnect(), so the two can never
        # interleave (e.g. a disconnect() finishing an old lifecycle
        # while a connect() from another thread is starting a new one).
        # It must be a different lock from _lock because disconnect()
        # calls thread.join() while holding it, and we never want a
        # read/write transaction (which holds _lock) blocked on that
        # join.
        self._lifecycle_lock = threading.Lock()

        # See module docstring, point 1. Starts SET: nothing has
        # connect()ed yet, so that's correctly treated the same as
        # "stopped" everywhere this flag is checked.
        self._stopped = threading.Event()
        self._stopped.set()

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

        Safe to call more than once: if already running, this just
        re-checks the connection and leaves the existing supervisor
        alone - it does not start a second one. The only case this
        refuses is a previous disconnect() whose background thread
        hasn't actually finished shutting down yet (rare - it means a
        reconnect attempt was wedged past the shutdown timeout); we'd
        rather fail loudly and immediately here than let two lifecycles
        overlap on the same client.

        Serialized against disconnect() via _lifecycle_lock, so the two
        can never run at once and leave the manager in a state that's
        neither cleanly connected nor cleanly stopped.
        """

        with self._lifecycle_lock:
            old_thread = self._supervisor_thread
            if self._stopped.is_set() and old_thread is not None and old_thread.is_alive():
                self.logger.error(
                    "Cannot connect to {}:{} yet - the previous connection's "
                    "background thread is still shutting down",
                    self.ip, self.port,
                )
                return False

            self._stopped.clear()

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
        immediately without touching the socket again. Refuses if the
        manager is stopped (never connect()ed, or disconnect()ed since).

        On a fresh successful connect, waits POST_CONNECT_SETTLE_S
        before returning - see that constant's comment. This applies
        uniformly to every fresh connection, since both connect() and
        the background supervisor's reconnects go through this one
        method. Held under the same lock as everything else here,
        which is fine: it only adds latency to a connection attempt
        that just succeeded, not to a transaction on an
        already-established one.
        """

        with self._lock:
            if self._stopped.is_set():
                self.logger.debug("try_connect_once() refused - manager is stopped")
                return False

            if self._is_connected_unlocked():
                return True

            self.logger.debug(
                "Opening Modbus TCP socket to {}:{}", self.ip, self.port,
            )

            try:
                ok = bool(self._client.connect())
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

                # KG60-specific settle delay - see POST_CONNECT_SETTLE_S.
                time.sleep(POST_CONNECT_SETTLE_S)

                self.logger.debug(
                    "Post-connect settle ({}s) done for {}:{}",
                    POST_CONNECT_SETTLE_S, self.ip, self.port,
                )
            else:
                self.logger.debug(
                    "Modbus TCP socket failed at {}:{}", self.ip, self.port,
                )

            return ok

    def execute(self, action):
        """
        Run one Modbus transaction: execute(lambda client: client.read_coils(...)).

        This is the ONLY way anything outside this class may talk to the
        Modbus client - `_client` is private. Runs under the same lock as
        connect/close, so a transaction can never overlap a reconnect
        attempt or a disconnect, and refuses outright (raising
        ConnectionException) if the manager is stopped or not currently
        connected, same as try_connect_once() - so pymodbus never gets a
        chance to silently auto-reconnect on its own, outside our own
        connection-management logic.

        If the transaction itself raises a communication error, the
        socket is closed right here, atomically, under this same lock,
        before the exception is re-raised. Callers should NOT call
        drop() again for the same failure: by the time execute()
        returns, this failure has already been fully handled, and
        calling drop() afterwards risks closing a NEW connection that
        the background supervisor has since re-established in the
        meantime - exactly the stale-drop race that moving the close in
        here was meant to fix.

        Trade-off worth knowing: because a transaction holds this lock,
        disconnect() cannot close the socket out from under a call
        that's already in flight - a graceful shutdown may briefly wait
        for one outstanding transaction to finish or time out (bounded
        by `timeout`) before it actually closes anything. That's the
        correct trade: a socket must never be closed while something is
        mid-read on it.
        """

        with self._lock:
            if self._stopped.is_set():
                raise ConnectionException(
                    f"KG60 connection manager for {self.ip}:{self.port} is stopped"
                )

            if not self._is_connected_unlocked():
                raise ConnectionException(
                    f"KG60 connection manager for {self.ip}:{self.port} is not connected"
                )

            try:
                return action(self._client)
            except (ModbusException, ConnectionException, OSError) as exc:
                self.logger.error(
                    "Transaction on {}:{} failed - closing socket: {}",
                    self.ip, self.port, exc,
                )
                self._close_socket(f"execute() failed: {exc}")
                raise

    def is_connected(self):
        with self._lock:
            return self._is_connected_unlocked()

    def disconnect(self):
        """
        Graceful, user-requested shutdown.

        Stops the background reconnector for good, and refuses any new
        transaction - nothing will try to reconnect, and execute() will
        raise instead of running, until connect() is called again.

        Serialized against connect() via _lifecycle_lock - see connect()
        for why.
        """

        with self._lifecycle_lock:
            self.logger.info("disconnect() requested for {}:{}", self.ip, self.port)
            self._stopped.set()
            self._close_socket("user disconnect")
            self._stop_supervisor()
            self.logger.success(
                "Disconnected from KG60 at {}:{}", self.ip, self.port,
            )

    def drop(self, reason):
        """
        Manual/diagnostic "force this connection down right now."

        Normal mid-command communication failures no longer need this -
        execute() now closes a failed socket itself, atomically, the
        instant a transaction raises (see execute()'s docstring). Use
        drop() only when YOU want to intentionally invalidate the
        current socket outside of a failed transaction. Closes the
        socket and does nothing else - the background thread (already
        running) notices on its next check and starts recovering on its
        own.
        """

        if self._stopped.is_set():
            self.logger.debug("drop() ignored ({}) - manager is stopped", reason)
            return

        self.logger.warning("Dropping KG60 connection: {}", reason)
        self._close_socket(reason)

    # ================================================================
    # INTERNAL
    # ================================================================

    def _is_connected_unlocked(self):
        try:
            return bool(self._client.connected)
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
                self._client.close()
            except Exception as exc:
                self.logger.error(
                    "Error while closing socket to {}:{}: {}",
                    self.ip, self.port, exc,
                )

    def _delay_after(self, attempt):
        """Seconds to wait after a failed reconnect attempt (1-based),
        capped at reconnect_max_delay_s: 1, 2, 3, 4, 5, 5, 5, ..."""
        return min(float(attempt), self.reconnect_max_delay_s)

    def _start_supervisor(self):
        if self._supervisor_thread is not None and self._supervisor_thread.is_alive():
            self.logger.debug("Reconnect supervisor already running")
            return

        self._supervisor_thread = threading.Thread(
            target=self._supervise,
            # Includes the IP so multiple KG60 modules are
            # distinguishable in thread dumps/diagnostics instead of
            # all showing up as the same name.
            name=f"kg60-reconnect-{self.ip}",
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
        # _stopped is already set above, before this runs. The thread's
        # waits are Event.wait() calls, which return immediately once
        # the event is set - even mid-wait - so this join should return
        # quickly, not after a full backoff delay.
        thread.join(timeout=self.timeout + 1.0)

        if thread.is_alive():
            # Do NOT clear the reference here. connect() needs to be
            # able to see that this thread is still alive so it can
            # refuse to start a second one on top of it.
            self.logger.warning(
                "Reconnect supervisor did not stop within {:.1f}s - "
                "it is still shutting down in the background",
                self.timeout + 1.0,
            )
        else:
            self.logger.info("Reconnect supervisor stopped")
            self._supervisor_thread = None

    def _supervise(self):
        self.logger.debug("Reconnect supervisor loop entered")
        attempt = 0

        while not self._stopped.wait(SUPERVISOR_CHECK_INTERVAL_S):
            if self.is_connected():
                attempt = 0
                continue

            attempt += 1
            self.logger.warning(
                "KG60 link at {}:{} is down - reconnect attempt {} (no attempt limit)",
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

            if self._stopped.wait(delay):
                self.logger.debug("Reconnect wait interrupted by disconnect()")
                return

        self.logger.debug("Reconnect supervisor loop exiting (disconnect requested)")
