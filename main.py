from pathlib import Path
import time

from loguru import logger
from kg60_controller import KG60Controller


CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"

logger.add(
    "kbController.log",
    rotation="1 MB",
)


def main():

    kg60 = KG60Controller(CONFIG_PATH, logger=logger)

    if not kg60.connect():
        logger.error("Cannot start - KG60 connection failed")
        return

    try:

        # ============================================================
        # 1. READ RAW INPUTS
        # ============================================================

        raw_inputs = kg60.read_inputs_raw()

        logger.debug("RAW inputs Din0-Din5: {}", raw_inputs)

        # With nothing connected you may see:
        #
        # [True, True, True, True, True, True]
        #
        # THIS IS NORMAL FOR KG60.


        # ============================================================
        # 2. READ LOGICAL INPUTS
        # ============================================================

        inputs = kg60.read_inputs()

        logger.info("LOGICAL inputs Din0-Din5: {}", inputs)

        # With:
        #
        # input_active_low: true
        #
        # and nothing connected, this should normally be:
        #
        # [False, False, False, False, False, False]


        # ============================================================
        # 3. READ INDIVIDUAL INPUT
        # ============================================================

        din0_raw = kg60.read_input_raw(0)
        din0_active = kg60.read_input(0)
        din2_raw = kg60.read_input_raw(2)
        din2_active = kg60.read_input(2)

        logger.debug("Din0 raw={} active={}", din0_raw, din0_active)
        logger.debug("Din2 raw={} active={}", din2_raw, din2_active)


        # ============================================================
        # 4. READ ALL OUTPUTS
        # ============================================================

        outputs = kg60.read_outputs()

        logger.info("Dout0-Dout7 before test: {}", outputs)


        # ============================================================
        # 5. TURN DOUT3 ON
        # ============================================================

        logger.info("Turning Dout3 ON")

        if kg60.write_output(3, True):
            logger.success("Dout3 ON command sent successfully")

            time.sleep(0.2)
            state = kg60.read_output(3)

            if state is True:
                logger.success("Dout3 readback after ON command: {}", state)
            else:
                logger.warning("Dout3 readback after ON command: {}", state)


        # Keep it ON for 3 seconds.
        time.sleep(3)


        # ============================================================
        # 6. TURN DOUT3 OFF
        # ============================================================

        logger.info("Turning Dout3 OFF")

        if kg60.write_output(3, False):
            logger.success("Dout3 OFF command sent successfully")

            time.sleep(0.2)
            state = kg60.read_output(3)

            if state is False:
                logger.success("Dout3 readback after OFF command: {}", state)
            else:
                logger.warning("Dout3 readback after OFF command: {}", state)


        # ============================================================
        # 7. READ ALL OUTPUTS AGAIN
        # ============================================================

        outputs = kg60.read_outputs()

        logger.info("Dout0-Dout7 after test: {}", outputs)


        # ============================================================
        # 8. EXAMPLE VISION-SYSTEM LOGIC
        # ============================================================

        part_present = kg60.read_input(0)

        if part_present is None:

            logger.error("Could not read part-present sensor")

        elif part_present:

            logger.success("Part present - inspection can start")

            # Example:
            # inspection_passed = run_your_vision_model()

            inspection_passed = True

            if inspection_passed:
                logger.success("Inspection PASS -> Dout3 ON")
                kg60.write_output(3, True)

            else:
                logger.warning("Inspection FAIL -> Dout3 OFF")
                kg60.write_output(3, False)

        else:

            logger.info("No part detected")
            kg60.write_output(3, False)


    finally:

        kg60.disconnect()


if __name__ == "__main__":
    main()