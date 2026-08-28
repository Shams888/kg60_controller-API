import time
import yaml

from pymodbus.exceptions import ModbusException, ConnectionException

from connection_manager import ConnectionManager, DEFAULT_RECONNECT_MAX_DELAY_S


class KG60Controller:
    """KISAN KG60 [6050] Modbus TCP controller."""

    NUM_DIN = 6
    NUM_DOUT = 8

    # KG60 packs Din0-Din5 into this 16-bit Input Register.
    DIN_INPUT_REGISTER = 0x0080

    def __init__(self, config_path, *, logger):
        self.logger = logger

        with open(config_path, "r") as f:
            settings = yaml.safe_load(f) or {}

        settings = settings.get("kg60", settings)

        self.ip = settings["ip"]
        self.port = settings.get("port", 502)
        self.unit_id = settings.get("unit_id", 1)

        self.timeout = settings.get("timeout", 3)
        self.max_retries = settings.get("max_retries", 3)
        self.retry_delay = settings.get("retry_delay", 1)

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

        self.connection = ConnectionManager(
            self.ip,
            self.port,
            self.timeout,
            logger=self.logger,
            reconnect_max_delay_s=self.reconnect_max_delay_s,
        )

        self.logger.debug(
            "Loaded KG60 config: ip={}, port={}, unit_id={}, input_active_low={}, "
            "reconnect_max_delay_s={}",
            self.ip, self.port, self.unit_id, self.input_active_low,
            self.reconnect_max_delay_s,
        )

    # ================================================================
    # CONNECTION
    # ================================================================
    #
    # All connection state now lives in ConnectionManager
    # (connection_manager.py). It owns the client, the background
    # reconnect thread, and the disconnect()-vs-drop() split. These three
    # methods are thin delegations on purpose - nothing here should touch
    # the socket directly.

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

    def _with_retry(self, description, action):
        for attempt in range(1, self.max_retries + 1):

            if not self._ensure_connected():
                self.logger.warning(
                    "{} not sent - disconnected ({}/{})",
                    description, attempt, self.max_retries,
                )

                if attempt < self.max_retries:
                    time.sleep(self.retry_delay)

                continue

            try:
                result = action()

            except (ModbusException, ConnectionException, OSError) as exc:
                self.logger.error(
                    "{} communication error ({}/{}): {}",
                    description, attempt, self.max_retries, exc,
                )

                self.connection.drop(f"{description}: {exc}")

                if attempt < self.max_retries:
                    time.sleep(self.retry_delay)

                continue

            if result.isError():
                self.logger.error(
                    "{} rejected by KG60: {}",
                    description, result,
                )
                return None

            return result

        self.logger.error(
            "{} failed after {} attempts",
            description, self.max_retries,
        )

        return None

    # ================================================================
    # VALIDATION
    # ================================================================

    def _validate_din(self, address):
        if not 0 <= address < self.NUM_DIN:
            raise ValueError(
                f"Din address must be 0-{self.NUM_DIN - 1}, got {address}"
            )

    def _validate_dout(self, address):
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

    # ================================================================
    # DIGITAL INPUTS - INTERNAL
    # ================================================================

    def _read_input_word(self):
        """Read the complete 16-bit KG60 input register."""

        result = self._with_retry(
            "read input register",
            lambda: self.connection.client.read_input_registers(
                self.DIN_INPUT_REGISTER,
                count=1,
                device_id=self.unit_id,
            ),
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

    def read_inputs_raw(self, addresses=None):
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

        self._validate_din_list(addresses)

        word = self._read_input_word()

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

    def read_inputs(self, addresses=None):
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

        raw_states = self.read_inputs_raw(addresses)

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
            lambda: self.connection.client.read_coils(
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

        self._validate_dout_list(addresses)

        result = self._with_retry(
            "read Dout0-Dout7",
            lambda: self.connection.client.read_coils(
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
        """

        self._validate_dout(address)

        value = bool(value)

        result = self._with_retry(
            f"write Dout{address}={value}",
            lambda: self.connection.client.write_coil(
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

        Returns True only if every write succeeds.
        """

        self._validate_dout_list(values_by_address.keys())

        success = True

        for address, value in values_by_address.items():
            if not self.write_output(address, value):
                success = False

        return success

    # ================================================================
    # CONTEXT MANAGER
    # ================================================================

    def __enter__(self):
        if not self.connect():
            raise ConnectionError(
                f"Could not connect to KG60 {self.ip}:{self.port}"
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
        logger.error("Cannot start - KG60 connection failed")
        raise SystemExit(1)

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