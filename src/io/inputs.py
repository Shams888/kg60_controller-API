"""Read-only digital input access for the KG60."""

from ..kg60.constants import DIN_INPUT_REGISTER, NUM_DIN
from ..log import bind_component
from .validation import validate_din, validate_din_list


class DigitalInputs:
    def __init__(
        self,
        connection,
        retry,
        unit_id,
        input_active_low,
        logger,
        quiet=False,
    ):
        self.connection = connection
        self.retry = retry
        self.unit_id = unit_id
        self.input_active_low = input_active_low
        self.quiet = quiet
        self.logger = bind_component(logger, "inputs")
        self.logger.debug(
            "DigitalInputs ready: unit_id={} input_active_low={} din_count={}",
            unit_id,
            input_active_low,
            NUM_DIN,
        )

    def _debug(self, message, *args):
        if not self.quiet:
            self.logger.debug(message, *args)

    def read_input_word(self):
        self._debug("Reading input register 0x{:04X}", DIN_INPUT_REGISTER)
        result = self.retry.run(
            "read input register",
            lambda: self.connection.client.read_input_registers(
                DIN_INPUT_REGISTER,
                count=1,
                device_id=self.unit_id,
            ),
        )
        if result is None:
            if not self.quiet:
                self.logger.error("Input register read failed")
            return None

        word = result.registers[0]
        self._debug("Input register word=0x{:04X} ({})", word, word)
        return word

    def raw_to_active(self, raw):
        if raw is None:
            return None
        return (not raw) if self.input_active_low else bool(raw)

    def read_input_raw(self, address):
        validate_din(address)
        self._debug("read_input_raw(Din{})", address)
        word = self.read_input_word()
        if word is None:
            return None
        raw = bool(word & (1 << address))
        self._debug("Din{} raw={}", address, raw)
        return raw

    def read_inputs_raw(self, addresses=None):
        if addresses is None:
            addresses = list(range(NUM_DIN))
        validate_din_list(addresses)
        self._debug("read_inputs_raw(addresses={})", addresses)

        word = self.read_input_word()
        if word is None:
            return None

        states = {
            address: bool(word & (1 << address))
            for address in addresses
        }
        self._debug("Raw inputs: {}", states)
        return states

    def read_input(self, address):
        self._debug("read_input(Din{})", address)
        raw = self.read_input_raw(address)
        active = self.raw_to_active(raw)
        self._debug("Din{} logical={}", address, active)
        return active

    def read_inputs(self, addresses=None):
        self._debug("read_inputs(addresses={})", addresses)
        raw_states = self.read_inputs_raw(addresses)
        if raw_states is None:
            return None
        states = {
            address: self.raw_to_active(raw)
            for address, raw in raw_states.items()
        }
        self._debug("Logical inputs: {}", states)
        return states
