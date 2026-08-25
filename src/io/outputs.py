"""Digital output read/write for the KG60."""

from ..kg60.constants import NUM_DOUT
from ..log import bind_component
from .validation import validate_dout, validate_dout_list


class DigitalOutputs:
    def __init__(self, connection, retry, unit_id, logger, quiet=False):
        self.connection = connection
        self.retry = retry
        self.unit_id = unit_id
        self.quiet = quiet
        self.logger = bind_component(logger, "outputs")
        self.logger.debug(
            "DigitalOutputs ready: unit_id={} dout_count={}",
            unit_id,
            NUM_DOUT,
        )

    def _debug(self, message, *args):
        if not self.quiet:
            self.logger.debug(message, *args)

    def read_output(self, address):
        validate_dout(address)
        self._debug("read_output(Dout{})", address)
        result = self.retry.run(
            f"read Dout{address}",
            lambda: self.connection.client.read_coils(
                address,
                count=1,
                device_id=self.unit_id,
            ),
        )
        if result is None:
            if not self.quiet:
                self.logger.error("Dout{} read failed", address)
            return None

        state = bool(result.bits[0])
        self._debug("Dout{} = {}", address, state)
        return state

    def read_outputs(self, addresses=None):
        if addresses is None:
            addresses = list(range(NUM_DOUT))
        validate_dout_list(addresses)
        self._debug("read_outputs(addresses={})", addresses)

        result = self.retry.run(
            "read Dout0-Dout7",
            lambda: self.connection.client.read_coils(
                0,
                count=NUM_DOUT,
                device_id=self.unit_id,
            ),
        )
        if result is None:
            if not self.quiet:
                self.logger.error("Dout0-Dout7 read failed")
            return None

        states = {
            address: bool(result.bits[address])
            for address in addresses
        }
        self._debug("Outputs: {}", states)
        return states

    def write_output(self, address, value):
        validate_dout(address)
        value = bool(value)
        self.logger.info("write_output(Dout{}, {})", address, value)

        result = self.retry.run(
            f"write Dout{address}={value}",
            lambda: self.connection.client.write_coil(
                address,
                value,
                device_id=self.unit_id,
            ),
        )
        ok = result is not None
        if ok:
            self.logger.success("Dout{} write {} succeeded", address, value)
        else:
            self.logger.error("Dout{} write {} failed", address, value)
        return ok

    def write_outputs(self, values_by_address):
        self.logger.info("write_outputs({})", dict(values_by_address))
        validate_dout_list(values_by_address.keys())

        success = True
        for address, value in values_by_address.items():
            if not self.write_output(address, value):
                self.logger.error(
                    "write_outputs stopped succeeding at Dout{}",
                    address,
                )
                success = False

        if success:
            self.logger.success(
                "write_outputs completed for {} coils",
                len(values_by_address),
            )
        else:
            self.logger.error("write_outputs had one or more failures")
        return success
