"""Public KG60 controller facade. connect() delegates to ConnectionManager."""

from ..connection import ConnectionManager
from ..io.command_retry import CommandRetry
from ..io.inputs import DigitalInputs
from ..io.outputs import DigitalOutputs
from ..log import bind_component
from ..monitor import LiveYamlMonitor
from .config import load_settings, resolve_live_yaml_path
from .constants import DIN_INPUT_REGISTER, NUM_DIN, NUM_DOUT


class KG60Controller:
    """KISAN KG60 [6050] Modbus TCP controller."""

    NUM_DIN = NUM_DIN
    NUM_DOUT = NUM_DOUT
    DIN_INPUT_REGISTER = DIN_INPUT_REGISTER

    def __init__(self, config_path, *, logger):
        self.logger = bind_component(logger, "controller")
        self.logger.debug("Creating KG60Controller from {}", config_path)

        self.settings = load_settings(config_path, self.logger)
        self.connection = ConnectionManager(self.settings, logger)

        retry = CommandRetry(
            self.connection,
            self.settings.max_retries,
            self.settings.retry_delay,
            logger,
        )
        # Monitor uses a single attempt so the 0.2s poll rate is not stalled
        # by command retries. It never writes coils.
        monitor_retry = CommandRetry(
            self.connection, 1, 0, logger, quiet=True
        )
        self._inputs = DigitalInputs(
            self.connection,
            retry,
            self.settings.unit_id,
            self.settings.input_active_low,
            logger,
        )
        self._outputs = DigitalOutputs(
            self.connection,
            retry,
            self.settings.unit_id,
            logger,
        )
        monitor_inputs = DigitalInputs(
            self.connection,
            monitor_retry,
            self.settings.unit_id,
            self.settings.input_active_low,
            logger,
            quiet=True,
        )
        monitor_outputs = DigitalOutputs(
            self.connection,
            monitor_retry,
            self.settings.unit_id,
            logger,
            quiet=True,
        )
        self._monitor = LiveYamlMonitor(
            monitor_inputs,
            monitor_outputs,
            self.connection,
            self.settings,
            resolve_live_yaml_path(self.settings),
            logger,
        )
        self.logger.debug("KG60Controller assembled")

    def connect(self):
        self.logger.info("connect() forwarding to ConnectionManager")
        ok = self.connection.connect()
        if not ok:
            self.logger.error("ConnectionManager did not connect")
            return False
        self._monitor.start()
        self.logger.success("KG60 ready (live YAML monitor running)")
        return True

    def disconnect(self):
        self.logger.info("disconnect() requested - graceful shutdown")
        self.connection.request_stop()
        self._monitor.stop()
        self.connection.disconnect()
        self.logger.success("KG60 graceful disconnect finished")

    def is_connected(self):
        connected = self.connection.is_connected()
        self.logger.debug("is_connected() -> {}", connected)
        return connected

    def read_input_raw(self, address):
        return self._inputs.read_input_raw(address)

    def read_inputs_raw(self, addresses=None):
        return self._inputs.read_inputs_raw(addresses)

    def read_input(self, address):
        return self._inputs.read_input(address)

    def read_inputs(self, addresses=None):
        return self._inputs.read_inputs(addresses)

    def read_output(self, address):
        return self._outputs.read_output(address)

    def read_outputs(self, addresses=None):
        return self._outputs.read_outputs(addresses)

    def write_output(self, address, value):
        return self._outputs.write_output(address, value)

    def write_outputs(self, values_by_address):
        return self._outputs.write_outputs(values_by_address)

    def __enter__(self):
        if not self.connect():
            raise ConnectionError(
                f"Could not connect to KG60 {self.settings.ip}:{self.settings.port}"
            )
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is not None:
            self.logger.error(
                "Context exiting with {}: {}",
                exc_type.__name__,
                exc_value,
            )
        self.disconnect()
