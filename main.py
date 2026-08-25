from pathlib import Path
import time

from loguru import logger

from src.kg60 import KG60Controller
from src.log import setup_logger


CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"


def main():
    log = setup_logger(logger)
    log.info("KG60 application starting")
    log.debug("Config path={}", CONFIG_PATH.resolve())

    kg60 = KG60Controller(CONFIG_PATH, logger=log)

    log.info("Requesting connect via controller -> ConnectionManager")
    if not kg60.connect():
        log.error("Cannot start - KG60 connection failed")
        return

    try:
        _run_hardware_test(kg60, log)
    except Exception:
        log.exception("Unhandled error during KG60 hardware test")
        raise
    finally:
        log.info("Application shutdown: requesting graceful disconnect")
        kg60.disconnect()
        log.info("KG60 application stopped")


def _run_hardware_test(kg60, log):
    log.info("Hardware test begin")

    raw_inputs = kg60.read_inputs_raw()
    log.debug("RAW inputs Din0-Din5: {}", raw_inputs)

    inputs = kg60.read_inputs()
    log.info("LOGICAL inputs Din0-Din5: {}", inputs)

    din0_raw = kg60.read_input_raw(0)
    din0_active = kg60.read_input(0)
    din2_raw = kg60.read_input_raw(2)
    din2_active = kg60.read_input(2)
    log.debug("Din0 raw={} active={}", din0_raw, din0_active)
    log.debug("Din2 raw={} active={}", din2_raw, din2_active)

    outputs = kg60.read_outputs()
    log.info("Dout0-Dout7 before test: {}", outputs)

    log.info("Turning Dout3 ON")
    if kg60.write_output(3, True):
        log.success("Dout3 ON command sent successfully")
        time.sleep(0.2)
        state = kg60.read_output(3)
        if state is True:
            log.success("Dout3 readback after ON command: {}", state)
        else:
            log.warning("Dout3 readback after ON command: {}", state)

    time.sleep(3)

    log.info("Turning Dout3 OFF")
    if kg60.write_output(3, False):
        log.success("Dout3 OFF command sent successfully")
        time.sleep(0.2)
        state = kg60.read_output(3)
        if state is False:
            log.success("Dout3 readback after OFF command: {}", state)
        else:
            log.warning("Dout3 readback after OFF command: {}", state)

    outputs = kg60.read_outputs()
    log.info("Dout0-Dout7 after test: {}", outputs)

    _run_part_present_example(kg60, log)
    log.info("Hardware test complete")


def _run_part_present_example(kg60, log):
    part_present = kg60.read_input(0)
    if part_present is None:
        log.error("Could not read part-present sensor")
        return

    if part_present:
        log.success("Part present - inspection can start")
        inspection_passed = True
        if inspection_passed:
            log.success("Inspection PASS -> Dout3 ON")
            kg60.write_output(3, True)
        else:
            log.warning("Inspection FAIL -> Dout3 OFF")
            kg60.write_output(3, False)
        return

    log.info("No part detected")
    kg60.write_output(3, False)


if __name__ == "__main__":
    main()
