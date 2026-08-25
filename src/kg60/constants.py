"""KG60 hardware and default communication constants."""

NUM_DIN = 6
NUM_DOUT = 8

# KG60 packs Din0-Din5 into this 16-bit Input Register.
DIN_INPUT_REGISTER = 0x0080

DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 1
DEFAULT_TIMEOUT_S = 3.0
DEFAULT_COMMAND_RETRIES = 3
DEFAULT_COMMAND_RETRY_DELAY_S = 1.0
DEFAULT_INPUT_ACTIVE_LOW = True

# Unexpected disconnect: up to 30 tries, 1s + try-number seconds apart.
RECONNECT_MAX_TRIES = 30
RECONNECT_BASE_DELAY_S = 1.0
SUPERVISOR_CHECK_INTERVAL_S = 0.5

LIVE_YAML_POLL_S = 0.2
DEFAULT_LIVE_YAML_NAME = "kg60_live.yaml"
