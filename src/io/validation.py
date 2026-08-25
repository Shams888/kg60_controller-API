"""Address range checks for KG60 digital I/O."""

from ..kg60.constants import NUM_DIN, NUM_DOUT


def validate_din(address: int) -> None:
    if not 0 <= address < NUM_DIN:
        raise ValueError(f"Din address must be 0-{NUM_DIN - 1}, got {address}")


def validate_dout(address: int) -> None:
    if not 0 <= address < NUM_DOUT:
        raise ValueError(f"Dout address must be 0-{NUM_DOUT - 1}, got {address}")


def validate_din_list(addresses) -> None:
    for address in addresses:
        validate_din(address)


def validate_dout_list(addresses) -> None:
    for address in addresses:
        validate_dout(address)
