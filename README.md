# KISAN KG60 [6050] Python Controller

Python wrapper for a **KISAN KG60 [6050] Ethernet I/O module** over **Modbus TCP**.

`main.py` is the application entry point. All library code lives under `src/`.

- Connect / reconnect through a dedicated **connection manager**
- Read digital inputs (raw and logical)
- Read and write digital outputs
- Retry failed Modbus commands
- Live **read-only** YAML view of current I/O (`kg60_live.yaml`, 0.2 s poll)
- Detailed **loguru** logging (console + rotating file)

Hardware wiring, NPN sensor examples, and output load diagrams are in [KG60_README.md](KG60_README.md).

---

## Project structure

```text
kg60_controller-API/
├── main.py                    # entry point / hardware test
├── kg60_controller.yaml       # communication settings
├── kg60_live.yaml             # written at runtime (monitor only)
├── logs/                      # rotating logs (created at runtime)
├── README.md
├── KG60_README.md             # wiring and hardware reference
└── src/
    ├── kg60/                  # public controller, config, constants
    ├── connection/            # connect, reconnect, graceful disconnect
    ├── io/                    # digital inputs and outputs
    ├── monitor/               # live YAML snapshot thread
    └── log/                   # loguru setup
```

Each source file is kept under 200 lines. Packages are split so a directory stays small.

---

## Install

```bash
pip install pymodbus pyyaml loguru
```

| Package    | Purpose                                      |
| ---------- | -------------------------------------------- |
| `pymodbus` | Modbus TCP                                   |
| `pyyaml`   | Config load and live YAML file               |
| `loguru`   | Logging                                      |

Run from the project root so `src` imports resolve:

```bash
python main.py
```

---

## Network

Example working setup:

```text
PC Ethernet IP : 192.168.10.20
Subnet Mask    : 255.255.255.0
Gateway        : blank

KG60 IP        : 192.168.10.200
KG60 Port      : 502
Modbus Unit ID : 1
```

Before Python, confirm the device is reachable:

```powershell
ping -S 192.168.10.20 192.168.10.200
Test-NetConnection 192.168.10.200 -Port 502
```

---

## Configuration

Edit `kg60_controller.yaml`. Only `ip` is required; the rest have defaults in code.

```yaml
kg60:
  ip: "192.168.10.200"
  port: 502
  unit_id: 1

  timeout: 3
  max_retries: 3            # retries for one failed read/write
  retry_delay: 1

  reconnect_max_tries: 30   # connection manager reconnect budget
  input_active_low: true

  live_yaml_path: "kg60_live.yaml"
  live_yaml_poll_s: 0.2
```

| Setting                | Meaning |
| ---------------------- | ------- |
| `ip`                   | KG60 IP address |
| `port`                 | Modbus TCP port (502) |
| `unit_id`              | Modbus device / unit id |
| `timeout`              | Seconds to wait for one Modbus response |
| `max_retries`          | Retries for a single read/write command |
| `retry_delay`          | Seconds between those command retries |
| `reconnect_max_tries`  | Connection-manager reconnect attempts (default 30) |
| `input_active_low`     | Raw LOW → logical ACTIVE (NPN / sinking) |
| `live_yaml_path`       | Output file for the live I/O monitor |
| `live_yaml_poll_s`     | Monitor poll period in seconds (default 0.2) |

Relative `live_yaml_path` is resolved next to the config file.

---

## Connection manager

`KG60Controller.connect()` does not open the socket itself. It asks `ConnectionManager` to connect.

**Connect**

- Tries up to `reconnect_max_tries` (default 30)
- After failed try `N`, waits **`1 + N` seconds** (2 s, 3 s, … 31 s)
- On success, starts the reconnect supervisor and the live YAML monitor

**If the link drops**

- A background supervisor notices the disconnect
- It retries with the same 30-try / `1 + N` s policy
- Application I/O is **not** blocked for the full reconnect budget; a dropped command uses the shorter `max_retries` path

**Graceful disconnect**

`disconnect()` (and the context-manager `finally` path):

1. Signals stop so reconnect and in-flight I/O abort
2. Stops the live YAML thread
3. Stops the reconnect supervisor
4. Closes the Modbus TCP socket

A user-requested disconnect does **not** start another reconnect cycle.

---

## Live YAML monitor

Read-only. It never writes coils or inputs.

- Parallel thread, started on `connect()`, stopped on `disconnect()`
- Polls current Din/Dout at `live_yaml_poll_s` (default **0.2 s**)
- Writes `kg60_live.yaml` atomically (temp file, then replace)

Example:

```yaml
updated_at: '2026-08-25T02:32:05.544554+00:00'
connected: true
read_ok: true
monitor_only: true
controller:
  ip: 192.168.10.200
  port: 502
  unit_id: 1
inputs:
  Din0:
    raw: true
    active: false
  # Din1 .. Din5
outputs:
  Dout0: false
  # Dout1 .. Dout7
```

`raw` is the electrical bit. `active` is the logical state after `input_active_low`.

---

## Logging

`main.py` configures loguru via `src.log.setup_logger`:

- Console, DEBUG
- Rotating file `logs/kg60_controller.log` (1 MB, keep 10 files)
- Component tags: `controller`, `connection`, `inputs`, `outputs`, `monitor`, `modbus`

When embedding the controller, call `setup_logger` (or pass any loguru logger):

```python
from loguru import logger
from src.log import setup_logger
from src.kg60 import KG60Controller

log = setup_logger(logger)
kg60 = KG60Controller("kg60_controller.yaml", logger=log)
```

---

## Use from Python

```python
from pathlib import Path
from loguru import logger
from src.kg60 import KG60Controller
from src.log import setup_logger

CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"
log = setup_logger(logger)
kg60 = KG60Controller(CONFIG_PATH, logger=log)

if not kg60.connect():
    log.error("Cannot connect to KG60")
    raise SystemExit(1)

try:
    inputs = kg60.read_inputs()          # {0: False, ..., 5: True}
    raw = kg60.read_inputs_raw([0, 2])
    outputs = kg60.read_outputs()
    kg60.write_output(3, True)
    kg60.write_outputs({1: True, 3: False})
finally:
    kg60.disconnect()
```

Context manager form:

```python
with KG60Controller(CONFIG_PATH, logger=log) as kg60:
    kg60.read_inputs()
```

### Connection

| Call | Result |
| ---- | ------ |
| `kg60.connect()` | `True` connected, `False` failed after reconnect budget |
| `kg60.disconnect()` | Graceful shutdown |
| `kg60.is_connected()` | Current socket state |

### Digital inputs (read-only)

Addresses **0–5**. Do not write inputs from software; they come from sensors, switches, or other devices.

With `input_active_low: true` (default):

| Electrical | `read_input_raw` | `read_input` |
| ---------- | ---------------- | ------------ |
| Open / HIGH | `True` | `False` (inactive) |
| Pulled to GND / LOW | `False` | `True` (active) |
| Comms failure | `None` | `None` |

```python
kg60.read_input(0)                 # one logical input
kg60.read_inputs()                 # all Din0–Din5
kg60.read_inputs([0, 2])           # selected
kg60.read_input_raw(2)             # one raw bit
kg60.read_inputs_raw()             # all raw bits
```

### Digital outputs

Addresses **0–7**.

```python
kg60.read_output(3)
kg60.read_outputs()
kg60.write_output(3, True)         # True = ON, False = OFF
kg60.write_outputs({1: True, 3: False})
```

Writes return `True` only if the command succeeded. `None` on a read means communication failed.

---

## I/O map

| Signal | Terminal | Notes |
| ------ | -------- | ----- |
| Dout7 … Dout0 | 1 … 8 | Open-collector / sinking |
| +Vs | 9 | 24 V |
| GND | 10 | 0 V |
| Din0 … Din5 | 11 … 16 | Digital inputs |
| Input GND | 17 | Tie to terminal 10 |

Full power, NPN sensor, and relay wiring is in [KG60_README.md](KG60_README.md).

---

## Standalone test

From the project root:

```bash
python main.py
```

This connects through the connection manager, starts the live YAML monitor, exercises a few reads/writes, then disconnects cleanly. Watch `kg60_live.yaml` and `logs/kg60_controller.log` while it runs.
