from loguru import logger
from kg60_controller.machine_io import MachineIO
import time 


def main():

    io = MachineIO(logger=logger)

    io.connect()

    try:

        # io.move_vision_box_cylinder_up()
        # logger.info("Vision box cylinder is UP")
        # time.sleep(10)

        # io.move_vision_box_cylinder_down()
        # logger.info("Vision box cylinder is DOWN")
        # time.sleep(10)
        io.move_vision_box_cover_open()
        
        time.sleep(5)
        io.move_vision_box_cylinder_up()
        time.sleep(5)
        while True:
            logger.info(f"Vision box cover is OPEN: {io.check_vision_box_cover_open()}")
            logger.info(f"Vision box cover is CLOSE: {io.check_vision_box_cover_close()}")
            logger.info(f"Vision box cylinder is UP: {io.check_vision_box_cylinder_up()}")
            logger.info(f"Vision box cylinder is DOWN: {io.check_vision_box_cylinder_down()}")
            # time.sleep(0.1)
        #     break
        #     # io.move_vision_box_cover_close()
        #     # logger.info("Vision box cover is CLOSE")
        #     # time.sleep(10)
        # start = time.time()
        # while time.time() - start < 60:
        #     logger.info(f"Vision box cover is OPEN: {io.check_vision_box_cover_open()}")
        #     logger.info(f"Vision box cover is CLOSE: {io.check_vision_box_cover_close()}")
        #     logger.info(f"Vision box cylinder is UP: {io.check_vision_box_cylinder_up()}")
        #     logger.info(f"Vision box cylinder is DOWN: {io.check_vision_box_cylinder_down()}")
        #     time.sleep(1)
        # logger.info("Testing Gentry signals")
        # # logger.info(f"Gentry material input request: {io.check_gantry_input_product_request()}")
        # io.move_gantry_input_product_request(True)
        # logger.info("Gentry material input request is ACTIVE")
        # time.sleep(10)
        # io.move_gantry_input_product_request(False)
        # time.sleep(5)
        # io.move_gentry_material_discharge_request(True)
        # logger.info("Gentry material discharge request is ACTIVE")
        # time.sleep(10)
        # io.move_gentry_material_discharge_request(False)
        # time.sleep(5)
        # io.move_gantry_vision_first_stage_completed(True)
        # logger.info("Gentry vision first complete is ACTIVE")
        # time.sleep(10)
        # io.move_gantry_vision_first_stage_completed(False)
        # time.sleep(5)
        # io.move_gentry_material_discharge_request()
        # time.sleep(5)
        # io.move_gantry_vision_first_stage_completed()
        # time.sleep(5)
    finally:
        io.disconnect()


if __name__ == "__main__":
    main()