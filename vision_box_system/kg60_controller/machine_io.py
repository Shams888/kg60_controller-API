from pathlib import Path
import yaml

from kg60_controller.kg60_controller import KG60Controller


BASE_DIR = Path(__file__).parent
BOX_CONFIG = BASE_DIR / "kg60-box.yaml"
PLC_CONFIG = BASE_DIR / "kg60-plc.yaml"


class MachineIO:
    """Simple named machine I/O built on the existing KG60 controller."""

    def __init__(self, *, logger):
        self.box = KG60Controller(BOX_CONFIG, logger=logger)
        self.plc = KG60Controller(PLC_CONFIG, logger=logger)

        self._box_signals = self._load_signals(BOX_CONFIG)
        self._plc_signals = self._load_signals(PLC_CONFIG)

    @staticmethod
    def _load_signals(config_path):
        with open(config_path, "r") as f:
            config = yaml.safe_load(f) or {}
        return config["signals"]

    @staticmethod
    def _address(signals, group, name, key):
        address = signals[group][name][key]
        if address is None:
            raise ValueError(f"Signal '{name}' has no {key} address configured yet")
        return address

    def connect(self):
        return self.box.connect(), self.plc.connect()

    def disconnect(self):
        self.box.disconnect()
        self.plc.disconnect()

    # ============================================================
    # KG60-BOX INPUTS
    # ============================================================

    def check_vision_box_cylinder_down(self):
        din = self._address(
            self._box_signals, "inputs", "vision_box_cylinder_down", "din"
        )
        return self.box.read_input(din)

    def check_vision_box_cylinder_up(self):
        din = self._address(
            self._box_signals, "inputs", "vision_box_cylinder_up", "din"
        )
        return self.box.read_input(din)

    def check_vision_box_cover_close(self):
        din = self._address(
            self._box_signals, "inputs", "vision_box_cover_close", "din"
        )
        return self.box.read_input(din)

    def check_vision_box_cover_open(self):
        din = self._address(
            self._box_signals, "inputs", "vision_box_cover_open", "din"
        )
        return self.box.read_input(din)

    # ============================================================
    # KG60-BOX OUTPUTS
    # ============================================================

    def move_vision_box_cylinder_down(self):
        signal = self._box_signals["outputs"]["vision_box_cylinder_down"]
        return self.box.write_output(signal["dout"], signal["value"])

    def move_vision_box_cylinder_up(self):
        signal = self._box_signals["outputs"]["vision_box_cylinder_up"]
        return self.box.write_output(signal["dout"], signal["value"])

    def move_vision_box_cover_close(self):
        signal = self._box_signals["outputs"]["vision_box_cover_close"]
        return self.box.write_output(signal["dout"], signal["value"])

    def move_vision_box_cover_open(self):
        signal = self._box_signals["outputs"]["vision_box_cover_open"]
        return self.box.write_output(signal["dout"], signal["value"])

    # ============================================================
    # KG60-PLC INPUTS: GENTRY -> VISION
    # ============================================================

    def check_gantry_ready(self):
        din = self._address(
            self._plc_signals, "inputs", "gantry_ready", "din"
        )
        return self.plc.read_input(din)

    def check_gantry_input_product_completed(self):
        din = self._address(
            self._plc_signals, "inputs", "gantry_input_product_completed", "din"
        )
        return self.plc.read_input(din)

    def check_gantry_remove_product_completed(self):
        din = self._address(
            self._plc_signals, "inputs", "gantry_remove_product_completed", "din"
        )
        return self.plc.read_input(din)

    def check_gantry_2nd_stage_arrived(self):
        din = self._address(
            self._plc_signals,
            "inputs",
            "gantry_2nd_stage_arrived",
            "din",
        )
        return self.plc.read_input(din)

    # ============================================================
    # KG60-PLC OUTPUTS: VISION -> GENTRY
    # ============================================================

    def move_gantry_input_product_request(self, active=True):
        dout = self._address(
            self._plc_signals, "outputs", "gantry_input_product_request", "dout"
        )
        return self.plc.write_output(dout, active)

    def move_gantry_ok_product_remove_request(self, active=True):
        """OK route: the discharge request with the NG flag explicitly low.

        Dout5 is what discharges; Dout2 says only which route. The flag is
        driven low first rather than assumed low, so a good block cannot be
        sent down the NG route by a flag an earlier NG test left up.
        """
        remove = self._address(
            self._plc_signals,
            "outputs",
            "gantry_product_remove_request",
            "dout",
        )
        ng = self._address(self._plc_signals, "outputs", "product_is_ng", "dout")
        if active:
            lowered = self.plc.write_output(ng, False)
            return self.plc.write_output(remove, True) and lowered
        return self.plc.write_output(remove, False)

    def move_gantry_vision_first_stage_completed(self, active=True):
        dout = self._address(
            self._plc_signals, "outputs", "gantry_vision_first_stage_completed", "dout"
        )
        return self.plc.write_output(dout, active)

    def move_gantry_ng_product_remove_request(self, active=True):
        """NG route: the NG flag and the discharge request, together.

        Dout2 on its own asks for nothing — the gantry discharges on Dout5 —
        so a bad block needs both lines. The flag goes up first and comes down
        last, so there is no moment in which the gantry reads a discharge
        request without the route beside it and takes the block to OK.

        Both lines are written whatever the first write returns: a half-driven
        pair is worse than a failed one.
        """
        ng = self._address(self._plc_signals, "outputs", "product_is_ng", "dout")
        remove = self._address(
            self._plc_signals,
            "outputs",
            "gantry_product_remove_request",
            "dout",
        )
        if active:
            flagged = self.plc.write_output(ng, True)
            return self.plc.write_output(remove, True) and flagged
        released = self.plc.write_output(remove, False)
        return self.plc.write_output(ng, False) and released
    