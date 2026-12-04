"""A KG60 with no Modbus behind it, for `tests/test_kg60_controller.py`.

Same surface as `kg60_controller/kg60_controller.py`, plus two behaviours the
real boards have and a plain dict would not:

  * VISION BOX — a cylinder that takes time. Writing a coil clears both of that
    mechanism's limit switches and closes the far one after `TRAVEL_S`, which is
    what makes a stale latch visible.
  * GANTRY — a far side that answers. A momentary request line goes high and
    comes back down, and `ACK_S` later the matching acknowledge Din closes. Set
    `hold_ack` to keep the PREVIOUS acknowledge high across a new request, which
    is the case `clear_hold_s` exists for.

Which of the two a stub is comes from the addresses in `LIMITS` / `ACKS`, so one
class covers both boards.
"""

import threading
import time

TRAVEL_S = 0.05
ACK_S = 0.05

#: Vision box. Dout -> (Din closed when driven true, Din closed when driven false)
#: Matches `config/kg60_vision_box.yaml`: Dout3 cover, Dout4 plate.
LIMITS = {3: (3, 2), 4: (1, 0)}

#: Gantry. Dout -> the Din the far side raises in answer.
#: Matches `config/kg60_plc.yaml`: 7 load, 6 second stage, 5 discharge. Dout2 is
#: not in here on purpose: it is the NG ROUTE FLAG and not a request, so the
#: gantry answers the discharge on Dout5 whichever route it took the block down.
ACKS = {7: 1, 6: 3, 5: 2}


class KG60Controller:
    NUM_DIN, NUM_DOUT = 6, 8

    def __init__(self, config=None, *, logger, settings=None):
        self.logger = logger
        if isinstance(config, dict):
            settings = dict(config.get("kg60", config))
        settings = dict(settings or {})
        self.ip = settings.get("ip", "127.0.0.1")
        self.port = settings.get("port", 502)
        self.unit_id = settings.get("unit_id", 1)
        self.fail_reads = False
        #: The `attempts` value of every read_inputs call, in order.
        self.read_attempts = []
        self.fail_writes = False
        #: Emulate a far side that has not dropped last cycle's acknowledge yet.
        self.hold_ack = False
        #: Which board this is. Set by the test before `connect()`.
        self.gantry = False
        self._coils = {address: False for address in range(self.NUM_DOUT)}
        self._din = {address: False for address in range(self.NUM_DIN)}
        self._din[2] = True                      # cover closed
        self._din[0] = True                      # plate lowered
        self._connected = False
        self._lock = threading.RLock()

    @classmethod
    def from_settings(cls, settings, config_path=None, *, logger):
        return cls(settings, logger=logger)

    def connect(self):
        self._connected = True
        if self.gantry:
            with self._lock:
                # An idle gantry is clear of the box, and nothing has been
                # asked of it yet.
                self._din = {address: False for address in range(self.NUM_DIN)}
                self._din[0] = True              # gantry_ready
        return True

    def disconnect(self):
        self._connected = False

    def is_connected(self):
        return self._connected

    def write_output(self, address, value):
        if self.fail_writes:
            return False
        address = int(address)
        with self._lock:
            self._coils[address] = bool(value)
        if self.gantry:
            if value:
                self._acknowledge(ACKS.get(address))
            return True
        limits = LIMITS.get(address)
        if limits:
            reached = limits[0] if value else limits[1]
            leaving = limits[1] if value else limits[0]
            self._travel(reached, leaving)
        return True

    def _travel(self, reached, leaving):
        with self._lock:
            self._din[reached] = False
            self._din[leaving] = False

        def arrive():
            time.sleep(TRAVEL_S)
            with self._lock:
                self._din[reached] = True

        threading.Thread(target=arrive, daemon=True).start()

    def _acknowledge(self, din):
        if din is None:
            return
        if not self.hold_ack:
            with self._lock:
                self._din[din] = False

        def answer():
            time.sleep(ACK_S)
            with self._lock:
                self._din[din] = True

        threading.Thread(target=answer, daemon=True).start()

    def read_inputs(self, addresses=None, attempts=None):
        # `attempts` mirrors the real driver: the poll passes 1 so a failed
        # read is not retried while every input sits unreadable. Recorded so a
        # test can assert the poll asks for it.
        self.read_attempts.append(attempts)
        if self.fail_reads:
            return None
        with self._lock:
            addresses = range(self.NUM_DIN) if addresses is None else addresses
            return {int(a): self._din[int(a)] for a in addresses}

    def read_outputs(self, addresses=None):
        if self.fail_reads:
            return None
        with self._lock:
            addresses = range(self.NUM_DOUT) if addresses is None else addresses
            return {int(a): self._coils[int(a)] for a in addresses}
