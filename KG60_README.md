# KISAN KG60 [6050] Python Controller

A simple Python wrapper for controlling a **KISAN KG60 [6050] Ethernet I/O module** over **Modbus TCP**.

This project provides a clear interface for:

- Connecting to the KG60 over Ethernet
- Reading one or multiple digital inputs
- Reading raw digital input states for troubleshooting
- Reading one or multiple digital outputs
- Writing one or multiple digital outputs
- Automatic reconnect and retry handling
- Loading communication settings from `kg60_controller.yaml`
- Running the controller from another Python program
- Running `kg60_controller.py` directly as a standalone hardware test

---

# 1. Project Structure

Keep the files together:

```text
kisankg60/
│
├── kg60_controller.py
├── kg60_controller.yaml
├── main.py
└── KG60_README.md
```

---

# 2. Install Required Packages

```powershell
pip install pymodbus pyyaml loguru
```

| Package    | Purpose                      |
| ---------- | ---------------------------- |
| `pymodbus` | Modbus TCP communication     |
| `pyyaml`   | Loads `kg60_controller.yaml` |
| `loguru`   | Logging                      |

---

# 3. Network Configuration

Example working setup:

```text
PC Ethernet IP : 192.168.10.20
Subnet Mask    : 255.255.255.0
Gateway        : blank

KG60 IP        : 192.168.10.200
KG60 Port      : 502
Modbus Unit ID : 1
```

Wi-Fi can remain connected to the Internet at the same time.

Before running Python, test the connection:

```powershell
ping -S 192.168.10.20 192.168.10.200
```

Then test Modbus TCP:

```powershell
Test-NetConnection 192.168.10.200 -Port 502
```

Expected:

```text
TcpTestSucceeded : True
```

---

# 4. KG60 Power Wiring

```text
24 V POWER SUPPLY                KG60

+24V  -------------------------> Terminal 9  (+Vs)
0V    -------------------------> Terminal 10 (GND)
```

For the input common:

```text
Terminal 10 GND
       |
       +-----------------------> Terminal 17 Input GND
```

So:

```text
+24V --------------------------> Terminal 9

0V ----------------------------> Terminal 10
                                  |
                                  +--> Terminal 17
```

---

# 5. Digital Input Wiring

The KG60 has 6 digital inputs:

| Input     | Terminal |
| --------- | -------: |
| Din0      |       11 |
| Din1      |       12 |
| Din2      |       13 |
| Din3      |       14 |
| Din4      |       15 |
| Din5      |       16 |
| Input GND |       17 |

## Input Behavior

This project uses:

```yaml
input_active_low: true
```

With this setting:

```text
Din OPEN
   |
   +--> Raw state     = True
   +--> Logical state = False
```

When the Din terminal is connected to GND:

```text
Din ------ GND

Raw state     = False
Logical state = True
```

So for normal application logic:

```text
Logical True  = input ACTIVE
Logical False = input INACTIVE
```

---

## Simple Din2 Test

```text
KG60 Terminal 13 (Din2)
           |
           |
         SWITCH
           |
           |
KG60 Terminal 17 (Input GND)
```

Or temporarily use a jumper wire:

```text
Terminal 13 -------------- Terminal 17
   Din2                        GND
```

Expected:

```text
Din2 raw=False
Din2 active=True
```

Remove the jumper:

```text
Din2 raw=True
Din2 active=False
```

---

# 6. NPN / Sinking Sensor Input Example

For a typical 3-wire NPN sensor:

```text
SENSOR                         POWER / KG60

Brown  ----------------------> +24V
Blue   ----------------------> 0V
Black  ----------------------> Din0 / Din1 / Din2 / ...

0V     ----------------------> KG60 Terminal 10
KG60 Terminal 10 ------------> KG60 Terminal 17
```

When the sensor activates, it pulls the selected Din toward GND.

The software then sees:

```text
raw=False
active=True
```

---

# 7. Digital Output Wiring

The KG60 has 8 open-collector / sinking outputs.

| Output | Terminal |
| ------ | -------: |
| Dout7  |        1 |
| Dout6  |        2 |
| Dout5  |        3 |
| Dout4  |        4 |
| Dout3  |        5 |
| Dout2  |        6 |
| Dout1  |        7 |
| Dout0  |        8 |
| +Vs    |        9 |
| GND    |       10 |

The KG60 output does **not supply +24 V**.

When a Dout is ON, it provides a path toward GND.

```text
+24V
  |
 LOAD
  |
 Dout
  |
 KG60 internal transistor
  |
 GND
```

---

## Relay Example on Dout3

Dout3 is terminal 5.

```text
+24V --------------------+
                         |
                      RELAY COIL
                         |
                         +--------> KG60 Terminal 5 (Dout3)

0V ------------------------------> KG60 Terminal 10 (GND)

+24V ----------------------------> KG60 Terminal 9 (+Vs)
```

Turn Dout3 ON:

```python
kg60.write_output(3, True)
```

Turn Dout3 OFF:

```python
kg60.write_output(3, False)
```

---

# 8. `kg60_controller.yaml`

Example:

```yaml
kg60:
  # --- Network ---
  ip: "192.168.10.200"
  port: 502
  unit_id: 1

  # --- Timing / retries ---
  timeout: 3
  max_retries: 3
  retry_delay: 1

  # --- Input logic ---
  input_active_low: true
```

| Setting            | Meaning                                    |
| ------------------ | ------------------------------------------ |
| `ip`               | KG60 IP address                            |
| `port`             | Modbus TCP port                            |
| `unit_id`          | Modbus device ID                           |
| `timeout`          | Maximum wait for one communication attempt |
| `max_retries`      | Number of attempts for one failed command  |
| `retry_delay`      | Delay between retries                      |
| `input_active_low` | Converts raw LOW into logical ACTIVE       |

For the wiring shown in this README, use:

```yaml
input_active_low: true
```

---

# 9. Creating the Controller

```python
from pathlib import Path
from loguru import logger
from kg60_controller import KG60Controller

CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"

kg60 = KG60Controller(
    CONFIG_PATH,
    logger=logger,
)
```

---

# 10. Connect

```python
ok = kg60.connect()
```

Returns:

```text
True  = connected
False = connection failed
```

Recommended:

```python
if not kg60.connect():
    logger.error("Cannot connect to KG60")
    return
```

---

# 11. Disconnect

```python
kg60.disconnect()
```

Recommended structure:

```python
if not kg60.connect():
    return

try:
    # KG60 operations
    pass

finally:
    kg60.disconnect()
```

---

# 12. Check Connection State

```python
connected = kg60.is_connected()
```

Example:

```python
if kg60.is_connected():
    print("KG60 connected")
```

---

# 13. Important: Inputs Are Read-Only

You do **not write inputs from Python**.

Inputs come from:

- Sensors
- Switches
- Relays
- PLC outputs
- Other external devices

Python only reads the electrical state of Din.

Use:

```python
kg60.read_input(...)
kg60.read_inputs(...)
```

Outputs are controlled by Python using:

```python
kg60.write_output(...)
kg60.write_outputs(...)
```

---

# 14. Read One Input

Read Din0:

```python
state = kg60.read_input(0)
```

Possible return values:

```text
True  = Din0 ACTIVE
False = Din0 INACTIVE
None  = communication failure
```

Example:

```python
part_present = kg60.read_input(0)

if part_present is None:
    logger.error("Could not read Din0")

elif part_present:
    logger.success("Part present")

else:
    logger.info("No part present")
```

Read Din2:

```python
din2 = kg60.read_input(2)
```

---

# 15. Read Two or More Inputs

Read Din0 and Din2 together:

```python
inputs = kg60.read_inputs([0, 2])
```

Example result:

```python
{
    0: False,
    2: True
}
```

Meaning:

```text
Din0 = OFF
Din2 = ON
```

Read Din0, Din2 and Din5:

```python
inputs = kg60.read_inputs([0, 2, 5])
```

Example:

```python
{
    0: False,
    2: True,
    5: False
}
```

The KG60 stores all six Din states in one input register, so the wrapper reads that register once and extracts only the requested inputs.

---

# 16. Read All Inputs

```python
inputs = kg60.read_inputs()
```

Example:

```python
{
    0: False,
    1: False,
    2: True,
    3: False,
    4: False,
    5: False
}
```

Access one value:

```python
din2 = inputs[2]
```

---

# 17. Read Raw Input State

Raw functions are useful for:

- Wiring tests
- Sensor polarity checks
- Troubleshooting

Read raw Din2:

```python
raw = kg60.read_input_raw(2)
```

For this KG60 configuration:

```text
True  = HIGH / open
False = LOW / connected toward GND
```

Example:

```python
raw = kg60.read_input_raw(2)
active = kg60.read_input(2)

print("Din2 raw:", raw)
print("Din2 active:", active)
```

With Din2 pulled to GND:

```text
Din2 raw: False
Din2 active: True
```

---

# 18. Read Multiple Raw Inputs

Read Din0 and Din2 raw states:

```python
raw_inputs = kg60.read_inputs_raw([0, 2])
```

Example:

```python
{
    0: True,
    2: False
}
```

Read all raw inputs:

```python
raw_inputs = kg60.read_inputs_raw()
```

With nothing connected, you may see:

```python
{
    0: True,
    1: True,
    2: True,
    3: True,
    4: True,
    5: True
}
```

This is normal.

With:

```yaml
input_active_low: true
```

the logical version:

```python
kg60.read_inputs()
```

would return:

```python
{
    0: False,
    1: False,
    2: False,
    3: False,
    4: False,
    5: False
}
```

---

# 19. Write One Output

Turn Dout3 ON:

```python
ok = kg60.write_output(3, True)
```

Turn Dout3 OFF:

```python
ok = kg60.write_output(3, False)
```

Return:

```text
True  = write succeeded
False = write failed
```

Other examples:

```python
kg60.write_output(0, True)   # Dout0 ON
kg60.write_output(1, True)   # Dout1 ON
kg60.write_output(2, False)  # Dout2 OFF
kg60.write_output(7, True)   # Dout7 ON
```

Valid Dout addresses:

```text
0 - 7
```

---

# 20. Write Two or More Outputs

Turn Dout1 and Dout3 ON:

```python
ok = kg60.write_outputs({
    1: True,
    3: True,
})
```

Turn both OFF:

```python
ok = kg60.write_outputs({
    1: False,
    3: False,
})
```

Set several outputs differently:

```python
ok = kg60.write_outputs({
    0: True,
    2: False,
    5: True,
})
```

Meaning:

```text
Dout0 = ON
Dout2 = OFF
Dout5 = ON
```

The current wrapper sends one Modbus write command for each output in the dictionary.

---

# 21. Read One Output

```python
state = kg60.read_output(3)
```

Returns:

```text
True  = Dout3 ON
False = Dout3 OFF
None  = communication failure
```

Example:

```python
kg60.write_output(3, True)

state = kg60.read_output(3)

print(state)
```

Expected:

```text
True
```

---

# 22. Read Two or More Outputs

Read Dout1 and Dout3:

```python
outputs = kg60.read_outputs([1, 3])
```

Example result:

```python
{
    1: True,
    3: False
}
```

Meaning:

```text
Dout1 = ON
Dout3 = OFF
```

Read Dout0, Dout3 and Dout7:

```python
outputs = kg60.read_outputs([0, 3, 7])
```

---

# 23. Read All Outputs

```python
outputs = kg60.read_outputs()
```

Example:

```python
{
    0: False,
    1: True,
    2: False,
    3: False,
    4: False,
    5: False,
    6: False,
    7: False
}
```

---

# 24. Recommended API

Use these clear function names:

```python
# INPUTS
kg60.read_input(0)
kg60.read_inputs([0, 2])
kg60.read_inputs()

kg60.read_input_raw(0)
kg60.read_inputs_raw([0, 2])
kg60.read_inputs_raw()

# OUTPUTS
kg60.read_output(3)
kg60.read_outputs([1, 3])
kg60.read_outputs()

kg60.write_output(3, True)
kg60.write_outputs({
    1: True,
    3: False,
})
```

These names make it immediately clear whether the operation is working with Din or Dout.

---

# 25. Complete Simple Example

```python
from pathlib import Path
from loguru import logger
from kg60_controller import KG60Controller

CONFIG_PATH = Path(__file__).parent / "kg60_controller.yaml"


def main():
    kg60 = KG60Controller(CONFIG_PATH, logger=logger)

    if not kg60.connect():
        return

    try:
        # Read Din0 and Din2
        inputs = kg60.read_inputs([0, 2])

        if inputs is None:
            logger.error("Could not read inputs")
            return

        part_present = inputs[0]
        safety_sensor = inputs[2]

        logger.info("Din0 part_present={}", part_present)
        logger.info("Din2 safety_sensor={}", safety_sensor)

        # Example output logic
        if part_present and safety_sensor:
            kg60.write_outputs({
                1: True,
                3: True,
            })
        else:
            kg60.write_outputs({
                1: False,
                3: False,
            })

        # Read outputs back
        outputs = kg60.read_outputs([1, 3])
        logger.info("Output states: {}", outputs)

    finally:
        kg60.disconnect()


if __name__ == "__main__":
    main()
```

---

# 26. Standalone Controller Test

`kg60_controller.py` contains:

```python
if __name__ == "__main__":
```

so it can be tested directly.

Run:

```powershell
python kg60_controller.py
```

The standalone test can:

```text
Connect
   |
   v
Read all inputs
   |
   v
Read selected inputs
   |
   v
Read raw inputs
   |
   v
Read all outputs
   |
   v
Write selected outputs
   |
   v
Read selected outputs
   |
   v
Turn outputs OFF
   |
   v
Disconnect
```

When imported:

```python
from kg60_controller import KG60Controller
```

the standalone test does not run.

---

# 27. Function Reference

## Connection

| Function         | Purpose                    |
| ---------------- | -------------------------- |
| `connect()`      | Connect to KG60            |
| `disconnect()`   | Close the connection       |
| `is_connected()` | Check current socket state |

## Inputs

| Function                | Purpose                   | Example                   |
| ----------------------- | ------------------------- | ------------------------- |
| `read_input(n)`         | Read one logical Din      | `read_input(2)`           |
| `read_inputs(list)`     | Read selected logical Din | `read_inputs([0, 2])`     |
| `read_inputs()`         | Read all logical Din      | `read_inputs()`           |
| `read_input_raw(n)`     | Read one raw Din          | `read_input_raw(2)`       |
| `read_inputs_raw(list)` | Read selected raw Din     | `read_inputs_raw([0, 2])` |
| `read_inputs_raw()`     | Read all raw Din          | `read_inputs_raw()`       |

Valid Din:

```text
0 - 5
```

## Outputs

| Function                 | Purpose            | Example                              |
| ------------------------ | ------------------ | ------------------------------------ |
| `write_output(n, value)` | Set one Dout       | `write_output(3, True)`              |
| `write_outputs(dict)`    | Set multiple Dout  | `write_outputs({1: True, 3: False})` |
| `read_output(n)`         | Read one Dout      | `read_output(3)`                     |
| `read_outputs(list)`     | Read selected Dout | `read_outputs([1, 3])`               |
| `read_outputs()`         | Read all Dout      | `read_outputs()`                     |

Valid Dout:

```text
0 - 7
```

---

# 28. Input vs Output

## Inputs

Inputs come from external hardware into the KG60.

```text
Sensor / Switch
      |
      v
     Din
      |
      v
Python reads it
```

Example:

```python
kg60.read_input(2)
```

or:

```python
kg60.read_inputs([0, 2])
```

You do **not** write Din from Python.

---

## Outputs

Outputs go from Python/KG60 to external hardware.

```text
Python command
      |
      v
    KG60
      |
      v
    Dout
      |
      v
Relay / Lamp / PLC input
```

Example:

```python
kg60.write_output(3, True)
```

or:

```python
kg60.write_outputs({
    1: True,
    3: True,
})
```

---

# 29. Retry Behavior

Every Modbus command can retry up to:

```yaml
max_retries: 3
```

Basic behavior:

```text
Command requested
       |
       v
Connected?
  |        |
 yes       no
  |         |
  |      reconnect
  |         |
  +---------+
       |
       v
Send Modbus command
       |
       v
Success?
  |        |
 yes       no
  |         |
return    retry
```

After all retries fail:

```text
Read function  -> None
Write function -> False
```

---

# 30. Return Values

## Single Input

```python
state = kg60.read_input(0)
```

```text
True  = ACTIVE
False = INACTIVE
None  = communication failure
```

Always distinguish `False` from `None`:

```python
state = kg60.read_input(0)

if state is None:
    logger.error("Communication problem")
elif state:
    logger.success("Input active")
else:
    logger.info("Input inactive")
```

---

## Multiple Inputs

```python
states = kg60.read_inputs([0, 2])
```

Success:

```python
{
    0: False,
    2: True
}
```

Failure:

```python
None
```

---

## Single Output Write

```python
ok = kg60.write_output(3, True)
```

```text
True  = write completed
False = write failed
```

---

## Multiple Output Write

```python
ok = kg60.write_outputs({
    1: True,
    3: False,
})
```

```text
True  = all requested writes succeeded
False = one or more writes failed
```

---

# 31. Recommended Vision-System Pattern

```text
Sensor input
    |
    v
Read Din
    |
    v
Part detected?
    |
    v
Run vision inspection
    |
    +-----------+
    |           |
   PASS        FAIL
    |           |
    v           v
Write Dout   Write Dout
```

Example:

```python
inputs = kg60.read_inputs([0, 2])

if inputs is not None:
    part_present = inputs[0]
    safety_ok = inputs[2]

    if part_present and safety_ok:
        inspection_passed = run_inspection()

        if inspection_passed:
            kg60.write_outputs({
                1: True,
                3: False,
            })
        else:
            kg60.write_outputs({
                1: False,
                3: True,
            })
```

---

# 32. Common Problems

## Raw inputs are all `True`

Example:

```python
{
    0: True,
    1: True,
    2: True,
    3: True,
    4: True,
    5: True
}
```

This may be normal with nothing connected.

For application logic, use:

```python
kg60.read_inputs()
```

instead of:

```python
kg60.read_inputs_raw()
```

---

## Applying +24 V does not change Din

With the active-low wiring used here:

```text
Din OPEN -> raw True

Din connected to GND -> raw False
```

For a simple test:

```text
Din -> Input GND
```

---

## Output readback is ON but the load does not work

Remember the KG60 output is sinking.

Correct concept:

```text
+24V -> Load -> Dout
```

Also make sure:

```text
KG60 GND and power supply 0V are common.
```

---

## Cannot connect

Test:

```powershell
ping -S 192.168.10.20 192.168.10.200
```

Then:

```powershell
Test-NetConnection 192.168.10.200 -Port 502
```

The port test must use the correct Ethernet interface.

---

# 33. Quick Code Cheat Sheet

```python
# Connect
kg60.connect()

# -------------------------
# INPUTS
# -------------------------

# One input
kg60.read_input(0)

# Two inputs
kg60.read_inputs([0, 2])

# Three inputs
kg60.read_inputs([0, 2, 5])

# All inputs
kg60.read_inputs()

# One raw input
kg60.read_input_raw(2)

# Multiple raw inputs
kg60.read_inputs_raw([0, 2])

# All raw inputs
kg60.read_inputs_raw()

# -------------------------
# OUTPUTS
# -------------------------

# One output ON
kg60.write_output(3, True)

# One output OFF
kg60.write_output(3, False)

# Two outputs
kg60.write_outputs({
    1: True,
    3: True,
})

# Read one output
kg60.read_output(3)

# Read two outputs
kg60.read_outputs([1, 3])

# Read all outputs
kg60.read_outputs()

# Disconnect
kg60.disconnect()
```

---

# 34. Quick Wiring Cheat Sheet

## Power

```text
+24V -> Terminal 9
0V   -> Terminal 10

Terminal 10 -> Terminal 17
```

## Input Example

```text
Din2 Terminal 13
       |
     Switch
       |
Input GND Terminal 17
```

## Output Example

```text
+24V
 |
Relay / Load
 |
Dout3 Terminal 5

0V -> KG60 Terminal 10
```

---

# 35. Recommended Function Names

Use only:

```python
read_input()
read_inputs()

read_input_raw()
read_inputs_raw()

read_output()
read_outputs()

write_output()
write_outputs()
```

This keeps the API simple and makes it immediately clear whether every operation is dealing with:

```text
Din  = INPUT
Dout = OUTPUT
```
