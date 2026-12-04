import time
from collections.abc import Mapping

import yaml

from pymodbus.exceptions import ModbusException, ConnectionException

from kg60_controller.connection_manager import (
    ConnectionManager,
    DEFAULT_RECONNECT_MAX_DELAY_S,
)


class KG60Controller:
    """KISAN KG60 [6050] Modbus TCP controller."""

    NUM_DIN = 6
    NUM_DOUT = 8

    # KG60 packs Din0-Din5 into this 16-bit Input Register.
    DIN_INPUT_REGISTER = 0x0080

    def __init__(self, config, *, logger):
        """`config` is a path to a yaml file, or an already-loaded mapping.

        The mapping form is what `core/kg60_controller.py` passes: by the time
        the framework builds a controller it has already merged a
        `device_config:` file with the inline overrides in the board's own
        config, and handing that result back as a path would mean writing it to
        a temporary file for this constructor to read again.
        """
        self.logger = logger

        if isinstance(config, Mapping):
            config_path = "<mapping>"
            loaded = dict(config)
        else:
            config_path = config
            with open(config_path, "r") as f:
                loaded = yaml.safe_load(f)

        # Guard the YAML's overall shape before treating it like a
        # config mapping - without this, a file that's a list, a plain
        # scalar, or has "kg60:" pointing at something other than a
        # mapping produces a confusing AttributeError/TypeError/KeyError
        # from deep inside this method instead of one clear message.
        if loaded is None:
            loaded = {}
        elif not isinstance(loaded, dict):
            raise ValueError(
                f"{config_path}: YAML root must be a mapping, "
                f"got {type(loaded).__name__}"
            )

        settings = loaded.get("kg60", loaded)

        if not isinstance(settings, dict):
            raise ValueError(
                f"{config_path}: 'kg60' section must be a mapping, "
                f"got {type(settings).__name__}"
            )

        if "ip" not in settings:
            raise ValueError(f"{config_path}: 'kg60.ip' is required")

        self.ip = settings["ip"]
        self.port = settings.get("port", 502)
        self.unit_id = settings.get("unit_id", 1)

        self.timeout = settings.get("timeout", 3)
        self.max_retries = settings.get("max_retries", 3)
        self.retry_delay = settings.get("retry_delay", 1)
        # Backoff. 1.0 is the old behaviour: every gap the same.
        #
        # A short timeout and a short gap is NOT the same trade as a short
        # budget. Most lost transactions here come back within a few hundred
        # milliseconds, so a long first gap wastes seconds on the common case;
        # a few do not come back for many seconds, and for those the thing
        # that matters is the TOTAL time before the command is abandoned.
        # Growing the gap serves both: quick first look, patient last one.
        self.retry_backoff = settings.get("retry_backoff", 1.0)
        self.retry_delay_max = settings.get("retry_delay_max", 0)
        # Opening the socket is not a transaction and does not want the same
        # patience. 0 or unset derives one well clear of `timeout`.
        self.connect_timeout = settings.get("connect_timeout", 0)

        # KG60 input is normally HIGH when open.
        #
        # True:
        #   raw HIGH -> logical False
        #   raw LOW  -> logical True
        #
        # Useful for NPN/sinking sensors or contacts that pull
        # the input to GND when active.
        self.input_active_low = settings.get("input_active_low", True)

        # Unexpected disconnect: the connection manager retries forever,
        # this only caps the delay between attempts (see
        # connection_manager.py for why).
        self.reconnect_max_delay_s = settings.get(
            "reconnect_max_delay_s", DEFAULT_RECONNECT_MAX_DELAY_S
        )

        self._validate_config()

        self.connection = ConnectionManager(
            self.ip,
            self.port,
            self.timeout,
            logger=self.logger,
            reconnect_max_delay_s=self.reconnect_max_delay_s,
            connect_timeout=self.connect_timeout,
        )

        self.logger.debug(
            "Loaded KG60 config: ip={}, port={}, unit_id={}, input_active_low={}, "
            "reconnect_max_delay_s={}",
            self.ip, self.port, self.unit_id, self.input_active_low,
            self.reconnect_max_delay_s,
        )

    # ================================================================
    # CONFIG VALIDATION
    # ================================================================

    def _validate_config(self):
        """Reject an obviously-wrong config at startup instead of
        failing confusingly later - or worse, silently doing the wrong
        thing. The motivating example: in YAML, "false" (a quoted
        string) is truthy in Python, so a typo'd
        input_active_low: "false"
        would otherwise be silently treated as True forever."""

        if not isinstance(self.ip, str) or not self.ip.strip():
            raise ValueError(f"kg60.ip must be a non-empty string, got {self.ip!r}")

        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError(f"kg60.port must be an int 1-65535, got {self.port!r}")

        if type(self.unit_id) is not int or not 0 <= self.unit_id <= 247:
            raise ValueError(f"kg60.unit_id must be an int 0-247, got {self.unit_id!r}")

        if (
            not isinstance(self.timeout, (int, float))
            or isinstance(self.timeout, bool)
            or self.timeout <= 0
        ):
            raise ValueError(f"kg60.timeout must be a number > 0, got {self.timeout!r}")

        if type(self.max_retries) is not int or self.max_retries < 1:
            raise ValueError(
                f"kg60.max_retries must be an int >= 1, got {self.max_retries!r}"
            )

        if (
            not isinstance(self.retry_delay, (int, float))
            or isinstance(self.retry_delay, bool)
            or self.retry_delay < 0
        ):
            raise ValueError(
                f"kg60.retry_delay must be a number >= 0, got {self.retry_delay!r}"
            )

        if (
            not isinstance(self.retry_backoff, (int, float))
            or isinstance(self.retry_backoff, bool)
            or self.retry_backoff < 1
        ):
            raise ValueError(
                f"kg60.retry_backoff must be a number >= 1, got {self.retry_backoff!r}"
            )

        if (
            not isinstance(self.retry_delay_max, (int, float))
            or isinstance(self.retry_delay_max, bool)
            or self.retry_delay_max < 0
        ):
            raise ValueError(
                f"kg60.retry_delay_max must be a number >= 0, got {self.retry_delay_max!r}"
            )

        if (
            not isinstance(self.connect_timeout, (int, float))
            or isinstance(self.connect_timeout, bool)
            or self.connect_timeout < 0
        ):
            raise ValueError(
                f"kg60.connect_timeout must be a number >= 0, got {self.connect_timeout!r}"
            )

        if (
            not isinstance(self.reconnect_max_delay_s, (int, float))
            or isinstance(self.reconnect_max_delay_s, bool)
            or self.reconnect_max_delay_s <= 0
        ):
            raise ValueError(
                "kg60.reconnect_max_delay_s must be a number > 0, "
                f"got {self.reconnect_max_delay_s!r}"
            )

        if not isinstance(self.input_active_low, bool):
            raise TypeError(
                f"kg60.input_active_low must be true/false, got {self.input_active_low!r}"
            )

    # ================================================================
    # CONNECTION
    # ================================================================
    #
    # All connection state, and every Modbus transaction, now goes
    # through ConnectionManager (connection_manager.py) - it owns the
    # Modbus client privately, so nothing here touches it directly. It
    # also owns the background reconnect thread and the
    # disconnect()-vs-drop() split. These three methods are thin
    # delegations on purpose.

    def connect(self):
        return self.connection.connect()

    def disconnect(self):
        self.connection.disconnect()

    def is_connected(self):
        return self.connection.is_connected()

    def _ensure_connected(self):
        """Used by _with_retry(): a quick, single reconnect attempt before
        giving up on ONE command. Ongoing recovery in the background is
        ConnectionManager's job, not this method's."""

        if self.connection.is_connected():
            return True

        self.logger.warning(
            "KG60 disconnected - attempting a quick reconnect to {}:{} "
            "before this command",
            self.ip, self.port,
        )

        return self.connection.try_connect_once()

    # ================================================================
    # RETRY
    # ================================================================

    def _next_gap(self, gap):
        """The wait before the attempt after this one."""
        grown = gap * self.retry_backoff
        if self.retry_delay_max:
            return min(grown, self.retry_delay_max)
        return grown

    def retry_budget_s(self, attempts=None):
        """Total seconds before a command is abandoned, worst case.

        This is the number that decides whether a disturbance is survived, and
        it is not obvious from the four settings that produce it — so it is
        computed here rather than in somebody's head, and logged at open.
        """
        limit = self.max_retries if attempts is None else max(1, int(attempts))
        total = limit * float(self.timeout)
        gap = self.retry_delay
        for _ in range(limit - 1):
            total += gap
            gap = self._next_gap(gap)
        return total

    def _with_retry(self, description, action, attempts=None):
        """`action` is a function of one argument: the live pymodbus
        client. It's handed to ConnectionManager.execute() so the whole
        transaction runs under the same lock as connect/close - see
        connection_manager.py's execute() for why that matters.

        Note there's no drop() call in the except block below anymore:
        execute() now closes the socket itself, atomically, under its
        own lock, the instant a communication error happens - see
        connection_manager.py's execute(). Calling drop() again from
        here, after execute() already returned, would touch a socket
        that another thread may have already reconnected in the
        meantime - that stale-drop race is exactly what moving the
        close inside execute() avoids."""

        limit = self.max_retries if attempts is None else max(1, int(attempts))
        gap = self.retry_delay

        for attempt in range(1, limit + 1):

            if not self._ensure_connected():
                self.logger.warning(
                    "{} not sent - disconnected ({}/{})",
                    description, attempt, limit,
                )

                if attempt < limit:
                    time.sleep(gap)
                    gap = self._next_gap(gap)

                continue

            try:
                result = self.connection.execute(action)

            except (ModbusException, ConnectionException, OSError) as exc:
                # WARNING, not ERROR: an attempt with more attempts behind it
                # is a retry, and on this rig the retry is what normally
                # succeeds. `ConnectionManager.execute` has already logged the
                # same failure with the elapsed-silence context, so at ERROR
                # this was a third red line per attempt saying nothing new,
                # and an outage that recovered on its own painted the log red
                # for seven seconds. What is actually worth an ERROR is the
                # give-up below, and the fault the poll raises on its grace.
                self.logger.warning(
                    "{} communication error ({}/{}): {}",
                    description, attempt, limit, exc,
                )

                if attempt < limit:
                    time.sleep(gap)
                    gap = self._next_gap(gap)

                continue

            if result.isError():
                self.logger.error(
                    "{} rejected by KG60: {}",
                    description, result,
                )
                return None

            return result

        # Also WARNING for a POLL, which reissues in `poll_interval_s` and
        # whose real verdict is `input_read_failed` once the outage outlasts
        # the grace. A COMMAND giving up is different — nothing retries it and
        # the step fails — so that keeps its ERROR.
        give_up = self.logger.warning if limit < self.max_retries else self.logger.error
        give_up(
            "{} failed after {} attempt(s)",
            description, limit,
        )

        return None

    # ================================================================
    # VALIDATION
    # ================================================================

    def _validate_din(self, address):
        # type(x) is not int (rather than isinstance) on purpose: bool
        # is a subclass of int in Python, so isinstance(True, int) is
        # True - without this, write_output(True, True) would silently
        # pass validation and target Dout1.
        if type(address) is not int:
            raise TypeError(
                f"Din address must be int, got {type(address).__name__}"
            )
        if not 0 <= address < self.NUM_DIN:
            raise ValueError(
                f"Din address must be 0-{self.NUM_DIN - 1}, got {address}"
            )

    def _validate_dout(self, address):
        if type(address) is not int:
            raise TypeError(
                f"Dout address must be int, got {type(address).__name__}"
            )
        if not 0 <= address < self.NUM_DOUT:
            raise ValueError(
                f"Dout address must be 0-{self.NUM_DOUT - 1}, got {address}"
            )

    def _validate_din_list(self, addresses):
        for address in addresses:
            self._validate_din(address)

    def _validate_dout_list(self, addresses):
        for address in addresses:
            self._validate_dout(address)

    def _validate_dout_value(self, value):
        if not isinstance(value, bool):
            raise TypeError(
                f"Dout value must be bool, got {type(value).__name__}"
            )

    # ================================================================
    # DIGITAL INPUTS - INTERNAL
    # ================================================================

    def _read_input_word(self, attempts=None):
        """Read the complete 16-bit KG60 input register.

        `attempts` overrides `max_retries` for this one read. The poll passes
        1: a read that is reissued every `poll_interval_s` anyway gains
        nothing from being retried, and retrying it costs
        `max_retries` x (`timeout` + `retry_delay`) with every limit switch
        unreadable for the whole of it.
        """

        result = self._with_retry(
            "read input register",
            lambda client: client.read_input_registers(
                self.DIN_INPUT_REGISTER,
                count=1,
                device_id=self.unit_id,
            ),
            attempts=attempts,
        )

        if result is None:
            return None

        return result.registers[0]

    def _raw_to_active(self, raw):
        if raw is None:
            return None

        return not raw if self.input_active_low else raw

    # ================================================================
    # DIGITAL INPUTS - RAW
    # ================================================================

    def read_input_raw(self, address):
        """
        Read one raw digital input.

        True  = HIGH / open
        False = LOW / connected to GND
        None  = communication failure
        """

        self._validate_din(address)

        word = self._read_input_word()

        if word is None:
            return None

        return bool(word & (1 << address))

    def read_inputs_raw(self, addresses=None, attempts=None):
        """
        Read multiple raw inputs.

        Examples:
            read_inputs_raw()
                -> all Din0-Din5

            read_inputs_raw([0, 2])
                -> Din0 and Din2

        Returns a dictionary:
            {0: True, 2: False}
        """

        if addresses is None:
            addresses = list(range(self.NUM_DIN))
        else:
            # list(...) rather than using addresses as given: a
            # generator would get consumed by _validate_din_list()
            # below and then be empty by the time the dict comprehension
            # tries to iterate it again - silently returning {} instead
            # of raising or returning the requested values.
            addresses = list(addresses)

        self._validate_din_list(addresses)

        word = self._read_input_word(attempts=attempts)

        if word is None:
            return None

        return {
            address: bool(word & (1 << address))
            for address in addresses
        }

    # ================================================================
    # DIGITAL INPUTS - LOGICAL
    # ================================================================

    def read_input(self, address):
        """
        Read one logical digital input.

        True  = ACTIVE
        False = INACTIVE
        None  = communication failure
        """

        raw = self.read_input_raw(address)
        return self._raw_to_active(raw)

    def read_inputs(self, addresses=None, attempts=None):
        """
        Read multiple logical inputs.

        Examples:
            read_inputs()
                -> all Din0-Din5

            read_inputs([0, 2])
                -> only Din0 and Din2

        Returns:
            {0: False, 2: True}
        """

        raw_states = self.read_inputs_raw(addresses, attempts=attempts)

        if raw_states is None:
            return None

        return {
            address: self._raw_to_active(raw)
            for address, raw in raw_states.items()
        }

    # ================================================================
    # DIGITAL OUTPUTS - READ
    # ================================================================

    def read_output(self, address):
        """
        Read one digital output.

        True  = ON
        False = OFF
        None  = communication failure
        """

        self._validate_dout(address)

        result = self._with_retry(
            f"read Dout{address}",
            lambda client: client.read_coils(
                address,
                count=1,
                device_id=self.unit_id,
            ),
        )

        if result is None:
            return None

        return bool(result.bits[0])

    def read_outputs(self, addresses=None):
        """
        Read multiple outputs.

        Examples:
            read_outputs()
                -> all Dout0-Dout7

            read_outputs([1, 3])
                -> only Dout1 and Dout3

        Returns:
            {1: False, 3: True}
        """

        if addresses is None:
            addresses = list(range(self.NUM_DOUT))
        else:
            # See the same list(...) conversion in read_inputs_raw() -
            # a generator would otherwise be consumed by
            # _validate_dout_list() below and silently return no
            # results.
            addresses = list(addresses)

        self._validate_dout_list(addresses)

        result = self._with_retry(
            "read Dout0-Dout7",
            lambda client: client.read_coils(
                0,
                count=self.NUM_DOUT,
                device_id=self.unit_id,
            ),
        )

        if result is None:
            return None

        return {
            address: bool(result.bits[address])
            for address in addresses
        }

    # ================================================================
    # DIGITAL OUTPUTS - WRITE
    # ================================================================

    def write_output(self, address, value):
        """
        Write one digital output.

        Example:
            write_output(3, True)
            write_output(3, False)

        Returns True only if the write was CONFIRMED (the KG60 sent
        back a non-error response). Returns False if it was not
        confirmed - which means "we don't know whether it happened,"
        NOT "it definitely didn't happen." A timeout can occur after
        the KG60 already applied the command but before its response
        made it back over the network - write_coil is normally safe to
        retry (ON->ON->ON), but a False return by itself doesn't prove
        the output is still in its old state. Where that distinction
        matters, read the output back afterwards to confirm its actual
        state.
        """

        self._validate_dout(address)
        self._validate_dout_value(value)

        result = self._with_retry(
            f"write Dout{address}={value}",
            lambda client: client.write_coil(
                address,
                value,
                device_id=self.unit_id,
            ),
        )

        return result is not None

    def write_outputs(self, values_by_address):
        """
        Write multiple digital outputs.

        Example:
            write_outputs({
                1: True,
                3: False,
            })

        Returns True only if every write succeeds. NOTE: this is not
        atomic - writes are sent one at a time, in order. If a False
        comes back, some of the requested outputs may already have been
        written; it means "at least one write failed," not "nothing
        happened." For outputs that must change together-or-not-at-all,
        don't rely on this method to guarantee that.

        That said, a BAD ARGUMENT (a non-int address or a non-bool
        value anywhere in the dict) is checked for up front, before any
        write is sent - so a local validation error still means ZERO
        hardware writes, even though a mid-list network failure can
        still leave some outputs changed and others not.
        """

        items = list(values_by_address.items())

        self._validate_dout_list(address for address, _ in items)
        for _, value in items:
            self._validate_dout_value(value)

        success = True

        for address, value in items:
            if not self.write_output(address, value):
                success = False

        return success

    # ================================================================
    # CONTEXT MANAGER
    # ================================================================

    def __enter__(self):
        # Startup policy: if the KG60 isn't reachable yet, don't fail
        # hard - connect() has already started the background
        # supervisor regardless of whether this first attempt
        # succeeded, so we return self in a "waiting for KG60" state
        # and let it catch up on its own. This is consistent with how
        # a mid-run disconnect is already handled (reads return None,
        # writes return False, nothing crashes) - there's no reason to
        # treat "not connected yet at startup" any more harshly than
        # "not connected right now" ten minutes into a run.
        #
        # Because __enter__() no longer raises here, there's no
        # thread-leak risk either: Python only skips __exit__() when
        # __enter__() raises, and this always returns normally.
        if not self.connect():
            self.logger.warning(
                "KG60 {}:{} not reachable at startup - continuing in a "
                "degraded state; background reconnector will keep "
                "trying and commands will work once it connects",
                self.ip, self.port,
            )

        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.disconnect()


# ================================================================
# STANDALONE TEST
# ================================================================

if __name__ == "__main__":
    from pathlib import Path
    from loguru import logger

    CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"

    kg60 = KG60Controller(CONFIG_PATH, logger=logger)

    if not kg60.connect():
        logger.warning(
            "KG60 not reachable at startup - continuing in a degraded "
            "state; background reconnector will keep trying"
        )

    try:
        # ------------------------------------------------------------
        # READ ALL INPUTS
        # ------------------------------------------------------------

        inputs = kg60.read_inputs()
        logger.info("All inputs: {}", inputs)

        # ------------------------------------------------------------
        # READ TWO INPUTS
        # ------------------------------------------------------------

        inputs = kg60.read_inputs([0, 2])
        logger.info("Din0 and Din2: {}", inputs)

        # ------------------------------------------------------------
        # READ RAW INPUTS
        # ------------------------------------------------------------

        raw_inputs = kg60.read_inputs_raw([0, 2])
        logger.debug("Din0 and Din2 RAW: {}", raw_inputs)

        # ------------------------------------------------------------
        # READ ALL OUTPUTS
        # ------------------------------------------------------------

        outputs = kg60.read_outputs()
        logger.info("All outputs: {}", outputs)

        # ------------------------------------------------------------
        # WRITE TWO OUTPUTS
        # ------------------------------------------------------------

        logger.info("Turning Dout1 and Dout3 ON")

        if kg60.write_outputs({
            1: True,
            3: True,
        }):
            logger.success("Dout1 and Dout3 ON commands succeeded")

        time.sleep(3)

        # ------------------------------------------------------------
        # READ TWO OUTPUTS
        # ------------------------------------------------------------

        outputs = kg60.read_outputs([1, 3])
        logger.info("Dout1 and Dout3: {}", outputs)

        # ------------------------------------------------------------
        # TURN TWO OUTPUTS OFF
        # ------------------------------------------------------------

        logger.info("Turning Dout1 and Dout3 OFF")

        if kg60.write_outputs({
            1: False,
            3: False,
        }):
            logger.success("Dout1 and Dout3 OFF commands succeeded")

        outputs = kg60.read_outputs([1, 3])
        logger.info("Final Dout1 and Dout3: {}", outputs)

    finally:
        kg60.disconnect()