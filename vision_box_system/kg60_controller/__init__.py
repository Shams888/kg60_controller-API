"""The KISAN KG60 [6050] Modbus/TCP remote I/O driver, and its standalone panels.

`kg60_controller.py` is the driver: connect, read six digital inputs, write
eight digital outputs, with the retry and reconnect policy in
`connection_manager.py`. It knows nothing about this cell.

`machine_io.py` puts the cell's names on top of it — `move_vision_box_cover_open`,
`check_gantry_ready` — reading the two board configs in this folder, and is what
the hand-run scripts and the tkinter panels here use.

The inspection run does NOT go through `machine_io.py`. `core/kg60_controller.py`
drives the same `KG60Controller` from `config/kg60_vision_box.yaml` and
`config/kg60_plc.yaml`, because the run needs the latched states and the timing
policy that this folder has no reason to carry.

The class is imported lazily by name, so importing this package costs nothing
and does not require pymodbus.
"""

__all__ = ["KG60Controller", "ConnectionManager", "MachineIO"]


def __getattr__(name):
    if name == "KG60Controller":
        from kg60_controller.kg60_controller import KG60Controller

        return KG60Controller
    if name == "ConnectionManager":
        from kg60_controller.connection_manager import ConnectionManager

        return ConnectionManager
    if name == "MachineIO":
        from kg60_controller.machine_io import MachineIO

        return MachineIO
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
