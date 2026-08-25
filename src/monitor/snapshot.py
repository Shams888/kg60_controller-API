"""Build a read-only I/O snapshot for the live YAML monitor."""

from datetime import datetime, timezone

from ..kg60.constants import NUM_DIN, NUM_DOUT
from ..log import bind_component


def capture_snapshot(inputs, outputs, connection, settings, logger):
    log = bind_component(logger, "snapshot")
    now = datetime.now(timezone.utc).isoformat()
    connected = connection.is_connected()
    log.debug("Capturing snapshot connected={}", connected)

    snapshot = {
        "updated_at": now,
        "connected": connected,
        "read_ok": False,
        "monitor_only": True,
        "controller": {
            "ip": settings.ip,
            "port": settings.port,
            "unit_id": settings.unit_id,
        },
        "inputs": _empty_inputs(),
        "outputs": _empty_outputs(),
    }

    if not connected:
        log.debug("Skipping I/O read: controller is not connected")
        return snapshot

    raw = inputs.read_inputs_raw()
    logical = (
        {index: inputs.raw_to_active(value) for index, value in raw.items()}
        if raw is not None
        else None
    )
    coils = outputs.read_outputs()

    if raw is None or logical is None or coils is None:
        log.warning(
            "Snapshot read incomplete: raw={} logical={} outputs={}",
            raw is not None,
            logical is not None,
            coils is not None,
        )
        return snapshot

    snapshot["read_ok"] = True
    snapshot["inputs"] = {
        f"Din{index}": {
            "raw": bool(raw[index]),
            "active": bool(logical[index]),
        }
        for index in range(NUM_DIN)
    }
    snapshot["outputs"] = {
        f"Dout{index}": bool(coils[index])
        for index in range(NUM_DOUT)
    }
    log.debug("Snapshot read_ok=true inputs={} outputs={}", raw, coils)
    return snapshot


def io_view(snapshot):
    """Comparable view of I/O values, ignoring timestamps."""

    return {
        "connected": snapshot.get("connected"),
        "read_ok": snapshot.get("read_ok"),
        "inputs": snapshot.get("inputs"),
        "outputs": snapshot.get("outputs"),
    }


def _empty_inputs():
    return {
        f"Din{index}": {"raw": None, "active": None}
        for index in range(NUM_DIN)
    }


def _empty_outputs():
    return {f"Dout{index}": None for index in range(NUM_DOUT)}
