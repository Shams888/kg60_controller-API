from pathlib import Path
import time

from loguru import logger
from kg60_controller import KG60Controller


CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"

logger.add(
    "kg60_controller.log",
    rotation="1 MB",
    retention="30 days",
    # Reads/writes happen on the calling thread, but the reconnect
    # supervisor logs from its own background thread at the same time -
    # enqueue=True routes every log call through a single queue so
    # concurrent log lines from different threads can't interleave or
    # corrupt each other.
    enqueue=True,
)


def main():

    kg60 = KG60Controller(CONFIG_PATH, logger=logger)

    if not kg60.connect():
        # Don't bail out here: connect() has already started the
        # background reconnect supervisor regardless of whether this
        # first attempt succeeded. The application continues without
        # failing startup - reads below will return None and writes
        # will return False until the supervisor connects. Note that
        # THIS demo script still only runs its test sequence once and
        # then exits via disconnect() below - it doesn't itself run
        # forever waiting for the KG60. A real long-running vision
        # application would instead sit in a continuous loop, so the
        # background supervisor has an actual application lifetime to
        # reconnect during.
        logger.warning(
            "KG60 not reachable at startup - continuing; background "
            "reconnector will keep trying while this script runs"
        )

    try:

        # ============================================================
        # 1. READ RAW INPUTS
        # ============================================================

        raw_inputs = kg60.read_inputs_raw()

        logger.debug("RAW inputs Din0-Din5: {}", raw_inputs)

        # With nothing connected you may see:
        #
        # {0: True, 1: True, 2: True, 3: True, 4: True, 5: True}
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
        # {0: False, 1: False, 2: False, 3: False, 4: False, 5: False}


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
            logger.success("Dout3 ON command confirmed")

            time.sleep(0.2)
            state = kg60.read_output(3)

            if state is True:
                logger.success("Dout3 readback after ON command: {}", state)
            else:
                logger.warning("Dout3 readback after ON command: {}", state)
        else:
            logger.error("Dout3 ON command could not be confirmed")


        # Keep it ON for 3 seconds.
        time.sleep(3)


        # ============================================================
        # 6. TURN DOUT3 OFF
        # ============================================================

        logger.info("Turning Dout3 OFF")

        if kg60.write_output(3, False):
            logger.success("Dout3 OFF command confirmed")

            time.sleep(0.2)
            state = kg60.read_output(3)

            if state is False:
                logger.success("Dout3 readback after OFF command: {}", state)
            else:
                logger.warning("Dout3 readback after OFF command: {}", state)
        else:
            logger.error("Dout3 OFF command could not be confirmed")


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

            # Always check write_output()'s return value before logging
            # success - it means "the KG60 confirmed this command," not
            # "we asked for it." Logging success before checking would
            # claim a physical output changed when it might not have.
            if inspection_passed:
                if kg60.write_output(3, True):
                    logger.success("Inspection PASS -> Dout3 ON confirmed")
                else:
                    logger.error(
                        "Inspection PASS but Dout3 ON could not be confirmed"
                    )

            else:
                if kg60.write_output(3, False):
                    logger.warning("Inspection FAIL -> Dout3 OFF confirmed")
                else:
                    logger.error(
                        "Inspection FAIL but Dout3 OFF could not be confirmed"
                    )

        else:

            logger.info("No part detected")
            if not kg60.write_output(3, False):
                logger.error("No part detected but Dout3 OFF could not be confirmed")


    finally:

        kg60.disconnect()


if __name__ == "__main__":
    main()