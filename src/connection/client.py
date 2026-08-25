"""Thin Modbus TCP client helpers used by ConnectionManager."""

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusException


def create_client(ip, port, timeout, logger):
    logger.debug(
        "Creating ModbusTcpClient ip={} port={} timeout={}s",
        ip,
        port,
        timeout,
    )
    return ModbusTcpClient(ip, port=port, timeout=timeout)


def open_client(client, ip, port, logger) -> bool:
    logger.debug("Opening Modbus TCP socket to {}:{}", ip, port)
    try:
        ok = bool(client.connect())
    except (ModbusException, ConnectionException, OSError) as exc:
        logger.error("Modbus connect raised for {}:{}: {}", ip, port, exc)
        return False
    except Exception:
        logger.exception("Unexpected error connecting to {}:{}", ip, port)
        return False

    if ok:
        logger.success("Modbus TCP socket open at {}:{}", ip, port)
    else:
        logger.error("Modbus TCP socket failed at {}:{}", ip, port)
    return ok


def close_client(client, ip, port, logger) -> None:
    logger.debug("Closing Modbus TCP socket to {}:{}", ip, port)
    try:
        client.close()
    except Exception:
        logger.exception("Error while closing Modbus TCP socket to {}:{}", ip, port)
        return
    logger.info("Modbus TCP socket closed for {}:{}", ip, port)
