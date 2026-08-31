from pathlib import Path
import time

from loguru import logger
from kg60_controller import KG60Controller


BASE_DIR = Path(__file__).parent

CONFIG_KG60_1 = BASE_DIR / "kg60_201.yaml"
CONFIG_KG60_2 = BASE_DIR / "kg60_200.yaml"

TEST_OUTPUT = 7
MONITOR_CYCLES = 5
MONITOR_DELAY = 1


logger.add(
    "kg60_controller.log",
    rotation="1 MB",
    retention="30 days",
    enqueue=True,
)


def connect_controller(name, controller):
    """Start one controller and report its initial connection result."""

    logger.info(
        "Starting {} at {}:{}",
        name,
        controller.ip,
        controller.port,
    )

    if controller.connect():
        logger.success(
            "{} connected successfully at {}:{}",
            name,
            controller.ip,
            controller.port,
        )
        return True

    logger.warning(
        "{} not reachable at startup at {}:{} - "
        "background reconnect will continue while the program runs",
        name,
        controller.ip,
        controller.port,
    )

    return False


def test_inputs(name, controller):
    """Read raw/logical inputs from one KG60."""

    logger.info("========== {} INPUT TEST ==========", name)

    raw_inputs = controller.read_inputs_raw()
    logical_inputs = controller.read_inputs()

    logger.info(
        "{} RAW Din0-Din5: {}",
        name,
        raw_inputs,
    )

    logger.info(
        "{} LOGICAL Din0-Din5: {}",
        name,
        logical_inputs,
    )

    if raw_inputs is None or logical_inputs is None:
        logger.error(
            "{} input test FAILED - communication unavailable",
            name,
        )
        return False

    logger.success("{} input test PASSED", name)
    return True


def test_outputs(name, controller):
    """Read outputs, toggle Dout3 ON/OFF, and verify readback."""

    logger.info("========== {} OUTPUT TEST ==========", name)

    outputs = controller.read_outputs()

    logger.info(
        "{} Dout0-Dout7 before test: {}",
        name,
        outputs,
    )

    if outputs is None:
        logger.error(
            "{} output test FAILED - could not read outputs",
            name,
        )
        return False

    # ------------------------------------------------------------
    # ON TEST
    # ------------------------------------------------------------

    logger.info(
        "{} turning Dout{} ON",
        name,
        TEST_OUTPUT,
    )

    if not controller.write_output(TEST_OUTPUT, True):
        logger.error(
            "{} Dout{} ON command could not be confirmed",
            name,
            TEST_OUTPUT,
        )
        return False

    time.sleep(0.2)

    state = controller.read_output(TEST_OUTPUT)

    if state is not True:
        logger.error(
            "{} Dout{} ON readback FAILED: {}",
            name,
            TEST_OUTPUT,
            state,
        )

        # Try to leave the output in the safe OFF state.
        controller.write_output(TEST_OUTPUT, False)
        return False

    logger.success(
        "{} Dout{} ON confirmed and read back correctly",
        name,
        TEST_OUTPUT,
    )

    # Keep output ON briefly so it can be observed physically.
    time.sleep(2)

    # ------------------------------------------------------------
    # OFF TEST
    # ------------------------------------------------------------

    logger.info(
        "{} turning Dout{} OFF",
        name,
        TEST_OUTPUT,
    )

    if not controller.write_output(TEST_OUTPUT, False):
        logger.error(
            "{} Dout{} OFF command could not be confirmed",
            name,
            TEST_OUTPUT,
        )
        return False

    time.sleep(0.2)

    state = controller.read_output(TEST_OUTPUT)

    if state is not False:
        logger.error(
            "{} Dout{} OFF readback FAILED: {}",
            name,
            TEST_OUTPUT,
            state,
        )
        return False

    logger.success(
        "{} Dout{} OFF confirmed and read back correctly",
        name,
        TEST_OUTPUT,
    )

    outputs = controller.read_outputs()

    logger.info(
        "{} Dout0-Dout7 after test: {}",
        name,
        outputs,
    )

    logger.success("{} output test PASSED", name)
    return True


def monitor_both(kg60_1, kg60_2):
    """
    Read both KG60 modules repeatedly.

    This verifies that both controller objects can remain active in the
    same Python process while their independent reconnect supervisors
    are also running.
    """

    logger.info(
        "========== DUAL-CONTROLLER MONITOR TEST =========="
    )

    for cycle in range(1, MONITOR_CYCLES + 1):

        logger.info(
            "Dual-controller monitor cycle {}/{}",
            cycle,
            MONITOR_CYCLES,
        )

        inputs_1 = kg60_1.read_inputs()
        inputs_2 = kg60_2.read_inputs()

        outputs_1 = kg60_1.read_outputs()
        outputs_2 = kg60_2.read_outputs()

        logger.info(
            "KG60-201 | connected={} | inputs={} | outputs={}",
            kg60_1.is_connected(),
            inputs_1,
            outputs_1,
        )

        logger.info(
            "KG60-200 | connected={} | inputs={} | outputs={}",
            kg60_2.is_connected(),
            inputs_2,
            outputs_2,
        )

        time.sleep(MONITOR_DELAY)


def main():

    # ============================================================
    # CREATE TWO COMPLETELY INDEPENDENT KG60 CONTROLLERS
    # ============================================================

    kg60_1 = KG60Controller(
        CONFIG_KG60_1,
        logger=logger,
    )

    kg60_2 = KG60Controller(
        CONFIG_KG60_2,
        logger=logger,
    )

    try:

        # ========================================================
        # 1. CONNECT BOTH
        # ========================================================

        logger.info(
            "==============================================="
        )
        logger.info("CONNECTING BOTH KG60 CONTROLLERS")
        logger.info(
            "==============================================="
        )

        connect_controller(
            "KG60-201",
            kg60_1,
        )

        connect_controller(
            "KG60-200",
            kg60_2,
        )

        # ========================================================
        # 2. TEST INPUTS ON BOTH
        # ========================================================

        input_1_ok = test_inputs(
            "KG60-201",
            kg60_1,
        )

        input_2_ok = test_inputs(
            "KG60-200",
            kg60_2,
        )

        # ========================================================
        # 3. TEST OUTPUTS ON KG60-201
        # ========================================================

        output_1_ok = test_outputs(
            "KG60-201",
            kg60_1,
        )

        # ========================================================
        # 4. TEST OUTPUTS ON KG60-200
        # ========================================================

        output_2_ok = test_outputs(
            "KG60-200",
            kg60_2,
        )

        # ========================================================
        # 5. MONITOR BOTH TOGETHER
        # ========================================================

        monitor_both(
            kg60_1,
            kg60_2,
        )

        # ========================================================
        # 6. FINAL RESULT
        # ========================================================

        logger.info(
            "==============================================="
        )
        logger.info("FINAL DUAL-KG60 TEST RESULT")
        logger.info(
            "==============================================="
        )

        logger.info(
            "KG60-201 | inputs={} | outputs={}",
            "PASS" if input_1_ok else "FAIL",
            "PASS" if output_1_ok else "FAIL",
        )

        logger.info(
            "KG60-200 | inputs={} | outputs={}",
            "PASS" if input_2_ok else "FAIL",
            "PASS" if output_2_ok else "FAIL",
        )

        all_ok = (
            input_1_ok
            and input_2_ok
            and output_1_ok
            and output_2_ok
        )

        if all_ok:
            logger.success(
                "DUAL KG60 TEST PASSED - both controllers "
                "can read inputs and control outputs"
            )
        else:
            logger.error(
                "DUAL KG60 TEST FAILED - check the individual "
                "results above"
            )

    finally:

        # ========================================================
        # ALWAYS SHUT DOWN BOTH CONNECTION MANAGERS
        # ========================================================

        logger.info("Disconnecting KG60-201")
        kg60_1.disconnect()

        logger.info("Disconnecting KG60-200")
        kg60_2.disconnect()


if __name__ == "__main__":
    main()