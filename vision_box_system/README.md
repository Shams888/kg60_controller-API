# Vision Box: the two KG60 controllers

The KG60 code and configuration from the DL Motors cylinder-block inspection
system (Vision Box). That cell has two KISAN KG60 [6050] Modbus/TCP I/O boards:

| Board | Address | Job | Config |
|---|---|---|---|
| KG60-BOX | 192.168.21.200:502, unit 1 | Vision Box field I/O: top cover, bottom plate, air shower, six sensors | [`config/kg60_vision_box.yaml`](config/kg60_vision_box.yaml) |
| KG60-PLC | 192.168.11.200:502, unit 1 | Handshake with the gantry PLC: four requests out, four answers in | [`config/kg60_plc.yaml`](config/kg60_plc.yaml) |

Wiring diagrams for both boards (rev 0.3, matching those configs) are in
[`docs/wiring/`](docs/wiring/).

## Interactive demo

[`demo/index.html`](demo/index.html) is a 3D model of the Vision Box cell that
plays in sync with real CCTV footage of the cell (`demo/vision-box-cctv.mp4`),
with every KG60-BOX and KG60-PLC signal shown live as LEDs and waveforms. The
video drives the clock: play, pause, scrub or change speed and the 3D cell and
the I/O follow. Each panel (3D view, video, signals) has its own Hide
button; the remaining panels take the space, and Show buttons for hidden
panels appear in the corner of the first visible one. Signal timing is reconstructed from the configured cycle and
matched to the video by eye; it is not a recorded log.

## What is here

| Path | What it is |
|---|---|
| `kg60_controller/kg60_controller.py` | The Modbus driver (`KG60Controller`): connect, read 6 DIN, write 8 DOUT |
| `kg60_controller/connection_manager.py` | Retry, reconnect and silence handling used by the driver |
| `kg60_controller/__init__.py` | Package entry; imports lazily |
| `kg60_controller/machine_io.py` | Cell names on top of the driver, for hand-run scripts |
| `kg60_controller/kg60_gui*.py`, `main.py` | Standalone tkinter test panels and a small demo |
| `kg60_controller/kg60-*.yaml` | Board configs for those standalone panels |
| `core/kg60_controller.py` | `KG60Service`: runs both boards during inspection (latched states, timing, watchdogs) |
| `config/kg60_vision_box.yaml`, `config/kg60_plc.yaml` | The configs `KG60Service` reads |
| `tests/kg60_stub_driver.py` | A KG60 with no Modbus behind it, for testing without hardware |
| `scripts/kg60_signal_timeline.py` | Builds a signal timeline from recorded runs |
| `scripts/pin_kg60_nic_addresses.sh` | Pins the PC's two KG60 network addresses with netplan |

The inspection run loads the driver by name: `core/kg60_controller.py` imports
`kg60_controller.kg60_controller.KG60Controller`, which imports
`connection_manager.py`. The GUI panels, `machine_io.py` and `main.py` are not
used by the inspection run.

## What is not here

Only the KG60 files were copied. `core/kg60_controller.py` also imports four
modules from the inspection application that are not included:
`core.config`, `core.logging`, `core.sequence` and `core.signals`. The driver
package in `kg60_controller/` has no such dependency and runs on its own with
`pymodbus`, `pyyaml` and `loguru`.

The full KG60 test suite (`tests/test_kg60_controller.py`) was left out because
it needs the rest of the application.

## Known stale comment

`tests/kg60_stub_driver.py` still describes the old Vision Box outputs
(cover on DOUT3, plate on DOUT4). The current config uses cover on DOUT4,
plate on DOUT5 and the air shower on DOUT3.
